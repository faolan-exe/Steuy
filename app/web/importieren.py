import base64
import binascii
import re
import secrets
import shutil
import time
from pathlib import Path

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user

from app.domain.csvimport import FELDER, PFLICHT, CsvUngueltig, lies, vorschlag
from app.domain.datev_archiv import zu_viele_dateien
from app.domain.lexware_belege import BelegExport, ist_beleg_export
from app.domain.lexware_journal import ist_journal
from app.domain.rollen import Recht
from app.services.archivimport import (
    NichtGebraucht,
    importiere_archiv,
    ist_zahlungsliste,
    stand_nach_import,
    uebernehme_journal,
    uebernehme_zahlungen,
    zahlungslisten_im_zip,
)
from app.services.csvimport import importiere_artikel, importiere_kontakte
from app.services.kontakte import TYPEN
from app.services.rechnungseinstellungen import rechnungskreis
from app.services.rechte import darf
from app.web.rechte import braucht_recht

bp = Blueprint("importieren", __name__, url_prefix="/import")


def _art() -> str:
    art = request.values.get("art", "kontakte")
    return art if art in FELDER else "kontakte"


def _typ() -> str:
    typ = request.values.get("typ", "kunde")
    return typ if typ in TYPEN else "kunde"


@bp.get("")
@braucht_recht(Recht.STAMMDATEN)
def start():
    return render_template("import_start.html", art=_art(), typ=_typ())


def _zuordnung_aus_formular(art: str, spalten: int) -> dict[str, int | None]:
    zuordnung = {}
    for feld in FELDER[art]:
        wert = request.form.get(f"feld_{feld}", "")
        zuordnung[feld] = int(wert) if wert.isdigit() and int(wert) < spalten else None
    return zuordnung


def _seite(art, typ, inhalt, kopf, zeilen, zuordnung, ergebnis=None):
    fehlend = [FELDER[art][f][0] for f in PFLICHT[art] if zuordnung.get(f) is None]
    return render_template(
        "import_zuordnen.html",
        art=art,
        typ=typ,
        felder=FELDER[art],
        kopf=kopf,
        beispiele=zeilen[:5],
        anzahl=len(zeilen),
        zuordnung=zuordnung,
        daten=base64.b64encode(inhalt).decode(),
        ergebnis=ergebnis,
        fehlend=fehlend,
    )


@bp.post("/zuordnen")
@braucht_recht(Recht.STAMMDATEN)
def zuordnen():
    art, typ = _art(), _typ()
    datei = request.files.get("datei")
    inhalt = datei.read() if datei else b""
    try:
        kopf, zeilen = lies(inhalt)
    except CsvUngueltig as fehler:
        flash(str(fehler))
        return redirect(url_for("importieren.start", art=art, typ=typ))
    return _seite(art, typ, inhalt, kopf, zeilen, vorschlag(art, kopf))


@bp.post("/ausfuehren")
@braucht_recht(Recht.STAMMDATEN)
def ausfuehren():
    art, typ = _art(), _typ()
    try:
        inhalt = base64.b64decode(request.form.get("daten", ""), validate=True)
        kopf, zeilen = lies(inhalt)
    except (CsvUngueltig, binascii.Error, ValueError):
        flash("Die Datei ging verloren. Bitte noch einmal hochladen.")
        return redirect(url_for("importieren.start", art=art, typ=typ))
    zuordnung = _zuordnung_aus_formular(art, len(kopf))
    pruefen = request.form.get("aktion") != "importieren"
    if any(zuordnung.get(f) is None for f in PFLICHT[art]):
        pruefen = True
    if art == "kontakte":
        ergebnis = importiere_kontakte(zeilen, zuordnung, typ, current_user.id, pruefen=pruefen)
    else:
        ergebnis = importiere_artikel(zeilen, zuordnung, current_user.id, pruefen=pruefen)
    if pruefen:
        return _seite(art, typ, inhalt, kopf, zeilen, zuordnung, ergebnis)
    return render_template("import_ergebnis.html", art=art, ergebnis=ergebnis)


# ---------- Belegarchiv aus Lexware (DATEV-Format) ----------

TOKEN = re.compile(r"^[0-9a-f]{32}$")
ZWISCHENSPEICHER_TAGE = 1
ZWISCHENSPEICHER_MAX = 5  # offene Vorschauen gleichzeitig, je Person
MAX_DATEIEN_JE_ZIP = 20000  # ein Beleg-Export eines Jahres hat wenige tausend


def _zwischenspeicher() -> Path:
    return Path(current_app.config["ABLAGE_VERZEICHNIS"]).parent / "archiv-upload"


def _besitzer(unter: Path) -> str:
    try:
        return (unter / ".nutzer").read_text(encoding="ascii").strip()
    except OSError:
        return ""


def _alter(unter: Path) -> float:
    try:
        return unter.stat().st_mtime
    except OSError:  # gerade von einer anderen Anfrage gelöscht
        return 0.0


def _alte_aufraeumen(ordner: Path, nutzer_id: int) -> None:
    if not ordner.exists():
        return
    grenze = time.time() - ZWISCHENSPEICHER_TAGE * 86400
    eigene = []
    for unter in ordner.iterdir():
        if not unter.is_dir():
            continue
        if _alter(unter) < grenze:
            shutil.rmtree(unter, ignore_errors=True)
        elif _besitzer(unter) == str(nutzer_id):
            eigene.append(unter)
    # Höchstens ein paar offene Vorschauen je Person: Sonst füllt wiederholtes Hochladen die
    # Platte. Die Vorschauen anderer bleiben unberührt.
    eigene.sort(key=_alter, reverse=True)
    for unter in eigene[ZWISCHENSPEICHER_MAX - 1 :]:
        shutil.rmtree(unter, ignore_errors=True)


def _archiv_erlaubt() -> None:
    """Der Lexware-Import legt Kontakte, festgeschriebene Buchungen und Zahlungen an. Dafür
    braucht es alle drei Rechte, nicht nur das zum Buchen."""
    if not all(darf(current_user, r) for r in (Recht.STAMMDATEN, Recht.ZAHLUNGEN)):
        abort(403)


@bp.get("/archiv")
@braucht_recht(Recht.BUCHEN)
def archiv_start():
    _archiv_erlaubt()
    return render_template("import_archiv.html", ergebnisse=None, token=None, fertig=False)


@bp.post("/archiv")
@braucht_recht(Recht.BUCHEN)
def archiv():
    _archiv_erlaubt()
    ordner = _zwischenspeicher()
    token = request.form.get("token", "")
    if (
        token
        and TOKEN.fullmatch(token)
        and (ordner / token).is_dir()
        and _besitzer(ordner / token) == str(current_user.id)
    ):
        pfad = ordner / token
    else:
        hochgeladen = [d for d in request.files.getlist("dateien") if d and d.filename]
        if not hochgeladen:
            flash("Bitte mindestens eine ZIP-Datei auswählen.")
            return redirect(url_for("importieren.archiv_start"))
        inhalte = [(datei.filename[:200], datei.read()) for datei in hochgeladen]
        for name, daten in inhalte:
            # Vor allem anderen: Ein ZIP mit Millionen Einträgen kostet schon beim Öffnen
            # hunderte MB Speicher
            if zu_viele_dateien(daten, MAX_DATEIEN_JE_ZIP):
                flash(f"{name}: Das Archiv enthält zu viele Dateien.")
                return redirect(url_for("importieren.archiv_start"))
        _alte_aufraeumen(ordner, current_user.id)
        token = secrets.token_hex(16)
        pfad = ordner / token
        pfad.mkdir(parents=True)
        (pfad / ".nutzer").write_text(str(current_user.id), encoding="ascii")
        for nr, (name, daten) in enumerate(inhalte, start=1):
            (pfad / f"{nr:03d}.zip").write_bytes(daten)
            (pfad / f"{nr:03d}.name").write_text(name, encoding="utf-8")
    pruefen = request.form.get("aktion") != "importieren"
    bekannt: set = set()
    archive, listen, journale, belegexporte = [], [], [], []
    for zip_datei in sorted(pfad.glob("*.zip")):
        name = zip_datei.with_suffix(".name").read_text(encoding="utf-8")
        roh = zip_datei.read_bytes()
        if ist_journal(roh):
            journale.append((name, roh))
        elif ist_beleg_export(roh):
            belegexporte.append((name, roh))
        elif ist_zahlungsliste(roh):
            listen.append((name, roh))
        elif enthalten := zahlungslisten_im_zip(roh):
            listen.extend((name, daten) for daten in enthalten)
        else:
            archive.append((name, roh))
    ergebnisse = [
        (name, importiere_archiv(roh, current_user.id, pruefen, bekannt)) for name, roh in archive
    ]
    # Zahlungen erst nach den Buchungen, damit es etwas zum Zuordnen gibt. Das Journal hat die
    # genauen Zahlungsdaten aus Lexware; ist es dabei, braucht es die CSV-Listen nicht.
    if journale:
        belege = BelegExport([roh for _, roh in belegexporte])
        ergebnisse += [
            (name, uebernehme_journal(roh, current_user.id, pruefen, bekannt, belege))
            for name, roh in journale
        ]
        ergebnisse += [(name, NichtGebraucht()) for name, _ in listen]
        ergebnisse += [(name, NichtGebraucht("belegexport")) for name, _ in belegexporte]
    else:
        ergebnisse += [
            (name, uebernehme_zahlungen(roh, current_user.id, pruefen, bekannt))
            for name, roh in listen
        ]
        ergebnisse += [
            (name, NichtGebraucht("belegexport_ohne_journal")) for name, _ in belegexporte
        ]
    if not pruefen:
        shutil.rmtree(pfad, ignore_errors=True)
    return render_template(
        "import_archiv.html",
        ergebnisse=ergebnisse,
        token=token if pruefen else None,
        fertig=not pruefen,
        nachher=None if pruefen else stand_nach_import(),
        nachher_praefix=rechnungskreis().praefix,
    )


@bp.post("/nummernkreis")
@braucht_recht(Recht.EINSTELLUNGEN)
def nummernkreis_anschliessen():
    """Nächste Rechnungsnummer hinter die übernommenen Lexware-Nummern setzen."""
    from app.services.rechnungseinstellungen import NummerSchonVergeben, uebernimm_naechste_nummer

    try:
        naechste = int(request.form.get("naechste", ""))
        stellen = int(request.form.get("stellen", ""))
        if not (1 <= stellen <= 8 and 1 <= naechste < 10**stellen):
            raise ValueError
    except ValueError:
        abort(400)
    try:
        nummer = uebernimm_naechste_nummer(naechste, stellen, current_user.id)
    except NummerSchonVergeben as fehler:
        flash(str(fehler))
    else:
        flash(f"Deine nächste Rechnung bekommt die Nummer {nummer}.")
    return redirect(url_for("allgemein.pruefen"))
