"""Gruppenaktionen: Zeilen in einer Liste ankreuzen und gemeinsam erledigen.

Jede Zeile schickt „typ-id“. Ausgeführt wird jede Aktion einzeln und mit denselben Prüfungen wie
der Knopf am einzelnen Beleg. Was nicht geht (z. B. eine festgeschriebene Rechnung löschen), wird
übersprungen und danach genannt.
"""

import re
import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from flask import Blueprint, abort, flash, redirect, request, send_file, url_for
from flask_login import current_user

from app.domain.rollen import Recht
from app.domain.zahlung import ZAHLUNGSARTEN
from app.extensions import db
from app.models import (
    Artikel,
    Beleg,
    Benachrichtigung,
    Buchung,
    Kontakt,
    Rechnung,
    WiederkehrendeRechnung,
)
from app.services import ablage, benachrichtigungen, buchungen, wiederkehrend, zahlungen
from app.services import artikel as artikeldienst
from app.services import kontakte as kontaktdienst
from app.services.belege import BelegUngueltig, verwerfe
from app.services.rechnungen import loesche_entwurf
from app.services.rechte import darf
from app.services.versand import dateiname
from app.web.download import sauberer_name
from app.web.rechte import braucht_recht
from app.web.ziel import sicherer_pfad

bp = Blueprint("gruppen", __name__)

HOECHSTENS = 500
TYPEN = {
    "rechnung": Rechnung,
    "buchung": Buchung,
    "beleg": Beleg,
    "kontakt": Kontakt,
    "artikel": Artikel,
    "vorlage": WiederkehrendeRechnung,
    "meldung": Benachrichtigung,
}
EINTRAG = re.compile(r"([a-z]{1,12})-([1-9][0-9]{0,9})")


class Uebersprungen(ValueError):
    """Passt bei dieser Zeile nicht. Der Text sagt, warum."""


def _loesche_rechnung(rechnung: Rechnung) -> None:
    if not rechnung.ist_entwurf:
        raise Uebersprungen("ist festgeschrieben und kann nicht gelöscht werden")
    loesche_entwurf(rechnung, current_user.id)


def _loesche_buchung(buchung: Buchung) -> None:
    if not buchung.ist_entwurf:
        raise Uebersprungen("ist festgeschrieben und kann nur storniert werden")
    buchungen.loesche_entwurf(buchung, current_user.id)


def _verwirf_beleg(beleg: Beleg) -> None:
    if beleg.verworfen:
        raise Uebersprungen("ist schon verworfen")
    verwerfe(beleg, current_user.id)


def _zahlungsangaben() -> tuple[date, str]:
    try:
        datum = date.fromisoformat(request.form.get("bezahlt_am", ""))
    except ValueError:
        raise Uebersprungen("Datum der Zahlung fehlt") from None
    art = request.form.get("zahlungsart", "")
    if art not in ZAHLUNGSARTEN:
        raise Uebersprungen("Zahlungsart fehlt")
    return datum, art


def _bezahle_rechnung(rechnung: Rechnung) -> None:
    datum, art = _zahlungsangaben()
    if not rechnung.ist_rechnung or rechnung.status not in ("offen", "teilbezahlt"):
        raise Uebersprungen("ist nicht offen")
    zahlungen.erfasse_zahlung(
        rechnung,
        datum=datum,
        betrag_cent=rechnung.offen_cent,
        zahlungsart=art,
        angekommen_cent=None,
        notiz=None,
        nutzer_id=current_user.id,
    )


def _bezahle_buchung(buchung: Buchung) -> None:
    datum, art = _zahlungsangaben()
    if buchung.zahlstatus not in ("offen", "teilbezahlt"):
        raise Uebersprungen("ist nicht offen")
    buchungen.erfasse_zahlung(
        buchung,
        datum=datum,
        betrag_cent=buchung.offen_cent,
        zahlungsart=art,
        notiz=None,
        nutzer_id=current_user.id,
    )


def _archiviere(dienst, archiviert: bool) -> Callable:
    def ausfuehren(objekt) -> None:
        if objekt.archiviert == archiviert:
            raise Uebersprungen("ist schon archiviert" if archiviert else "ist nicht archiviert")
        dienst.setze_archiviert(objekt, archiviert, current_user.id)

    return ausfuehren


def _gib_tag(kontakt: Kontakt) -> None:
    tag = " ".join(request.form.get("tag", "").replace(",", " ").split())
    if not tag or len(tag) > 40:
        raise Uebersprungen("ein Tag braucht 1 bis 40 Zeichen")
    if not kontaktdienst.gib_tag(kontakt, tag, current_user.id):
        raise Uebersprungen("hat den Tag schon")


def _mit_versandrecht(aktion: Callable) -> Callable:
    """Wie bei der einzelnen Vorlage: Wer nicht versenden darf, steuert auch keinen Versand."""

    def ausfuehren(vorlage: WiederkehrendeRechnung) -> None:
        if vorlage.versand != "entwurf" and not darf(current_user, Recht.RECHNUNGEN_VERSENDEN):
            raise Uebersprungen("verschickt Rechnungen, dafür fehlt dir das Recht")
        aktion(vorlage)

    return ausfuehren


def _setze_aktiv(aktiv: bool) -> Callable:
    def ausfuehren(vorlage: WiederkehrendeRechnung) -> None:
        if vorlage.beendet:
            raise Uebersprungen("ist beendet")
        if vorlage.aktiv == aktiv:
            raise Uebersprungen("läuft schon" if aktiv else "ist schon pausiert")
        wiederkehrend.setze_aktiv(vorlage, aktiv, current_user.id)

    return _mit_versandrecht(ausfuehren)


@dataclass(frozen=True)
class Aktion:
    knopf: str
    fertig: tuple[str, str]  # Einzahl, Mehrzahl: „1 Entwurf gelöscht“, „3 Entwürfe gelöscht“
    fuer: dict[str, tuple[Recht, Callable]]
    frage: str | None = None


# Aktionen mit Eingabefeldern zuerst: Enter im Feld drückt den ersten Knopf der Leiste
AKTIONEN = {
    "bezahlt": Aktion(
        "Als bezahlt erfassen",
        ("Zahlung erfasst", "Zahlungen erfasst"),
        {
            "rechnung": (Recht.ZAHLUNGEN, _bezahle_rechnung),
            "buchung": (Recht.ZAHLUNGEN, _bezahle_buchung),
        },
    ),
    "tag": Aktion(
        "Tag geben",
        ("Kontakt hat den Tag bekommen", "Kontakte haben den Tag bekommen"),
        {"kontakt": (Recht.STAMMDATEN, _gib_tag)},
    ),
    "loeschen": Aktion(
        "Löschen",
        ("Eintrag gelöscht", "Einträge gelöscht"),
        {
            "rechnung": (Recht.ENTWUERFE, _loesche_rechnung),
            "buchung": (Recht.BELEGE, _loesche_buchung),
            "vorlage": (
                Recht.ENTWUERFE,
                _mit_versandrecht(lambda v: wiederkehrend.loesche(v, current_user.id)),
            ),
        },
        "Ausgewählte Entwürfe und Vorlagen endgültig löschen? Festgeschriebenes bleibt erhalten.",
    ),
    "verwerfen": Aktion(
        "Verwerfen",
        ("Beleg verworfen", "Belege verworfen"),
        {"beleg": (Recht.BELEGE, _verwirf_beleg)},
        "Ausgewählte Belege verwerfen? Die Dateien bleiben im Archiv erhalten.",
    ),
    "archivieren": Aktion(
        "Archivieren",
        ("Eintrag archiviert", "Einträge archiviert"),
        {
            "kontakt": (Recht.STAMMDATEN, _archiviere(kontaktdienst, True)),
            "artikel": (Recht.STAMMDATEN, _archiviere(artikeldienst, True)),
        },
        "Ausgewählte Einträge archivieren? Vorhandene Belege und offene Rechnungen bleiben, wie "
        "sie sind. Im Archiv kannst du alles wiederherstellen.",
    ),
    "wiederherstellen": Aktion(
        "Wiederherstellen",
        ("Eintrag wiederhergestellt", "Einträge wiederhergestellt"),
        {
            "kontakt": (Recht.STAMMDATEN, _archiviere(kontaktdienst, False)),
            "artikel": (Recht.STAMMDATEN, _archiviere(artikeldienst, False)),
        },
    ),
    "pausieren": Aktion(
        "Pausieren",
        ("Vorlage pausiert", "Vorlagen pausiert"),
        {"vorlage": (Recht.ENTWUERFE, _setze_aktiv(False))},
    ),
    "fortsetzen": Aktion(
        "Fortsetzen",
        ("Vorlage fortgesetzt", "Vorlagen fortgesetzt"),
        {"vorlage": (Recht.ENTWUERFE, _setze_aktiv(True))},
    ),
    "gelesen": Aktion(
        "Gelesen",
        ("Benachrichtigung gelesen", "Benachrichtigungen gelesen"),
        {
            "meldung": (
                Recht.ANSEHEN,
                lambda m: benachrichtigungen.markiere_gelesen(current_user, m.id),
            )
        },
    ),
    "ungelesen": Aktion(
        "Ungelesen",
        ("Benachrichtigung wieder neu", "Benachrichtigungen wieder neu"),
        {
            "meldung": (
                Recht.ANSEHEN,
                lambda m: benachrichtigungen.markiere_ungelesen(current_user, m.id),
            )
        },
    ),
}


@bp.app_context_processor
def fuer_templates():
    def gruppenaktionen(*typen: str) -> list[tuple[str, Aktion]]:
        """Aktionen, die es für diese Zeilen gibt und die der Nutzer ausführen darf."""
        return [
            (name, aktion)
            for name, aktion in AKTIONEN.items()
            if any(t in aktion.fuer and darf(current_user, aktion.fuer[t][0]) for t in typen)
        ]

    return {
        "gruppenaktionen": gruppenaktionen,
        "heute_iso": date.today().isoformat(),
        "gruppen_zahlungsarten": ZAHLUNGSARTEN,
    }


def _auswahl() -> list[tuple[str, int]]:
    eintraege = {}
    for wert in request.form.getlist("auswahl"):
        treffer = EINTRAG.fullmatch(wert)
        if not treffer or treffer[1] not in TYPEN or int(treffer[2]) >= 2**31:
            abort(400)
        eintraege[(treffer[1], int(treffer[2]))] = True
    if len(eintraege) > HOECHSTENS:
        abort(400, f"Bitte höchstens {HOECHSTENS} Einträge auf einmal auswählen.")
    return list(eintraege)


def _name(objekt) -> str:
    if isinstance(objekt, Rechnung):
        return " ".join(filter(None, (objekt.anzeige_nummer, objekt.empfaenger_name)))
    if isinstance(objekt, Buchung):
        return objekt.belegnummer or objekt.partner or "Buchung"
    if isinstance(objekt, Beleg):
        return objekt.dateiname
    return getattr(objekt, "name", None) or getattr(objekt, "bezeichnung", None) or "Eintrag"


@bp.post("/gruppenaktion")
@braucht_recht(Recht.ANSEHEN)
def ausfuehren():
    """Jede Aktion prüft ihr eigenes Recht, hier reicht deshalb das zum Ansehen."""
    aktion = AKTIONEN.get(request.form.get("aktion", ""))
    if aktion is None:
        abort(400)
    zurueck = sicherer_pfad(request.form.get("zurueck"), url_for("allgemein.start"))
    auswahl = _auswahl()
    if not auswahl:
        flash("Nichts ausgewählt.")
        return redirect(zurueck)
    for typ, _nr in auswahl:
        if typ not in aktion.fuer:
            abort(400)
        if not darf(current_user, aktion.fuer[typ][0]):
            abort(403)
    fertig, gruende = 0, []
    for typ, nr in auswahl:
        objekt = db.session.get(TYPEN[typ], nr)
        if objekt is None:
            continue  # inzwischen von jemand anderem gelöscht
        name = _name(objekt)
        try:
            aktion.fuer[typ][1](objekt)
        except (
            Uebersprungen,
            BelegUngueltig,
            buchungen.BuchungUngueltig,
            zahlungen.ZahlungUngueltig,
            wiederkehrend.VorlageUngueltig,
        ) as fehler:
            db.session.rollback()
            gruende.append(f"{name}: {fehler}")
        else:
            fertig += 1
    if fertig:
        flash(f"{fertig} {aktion.fertig[0 if fertig == 1 else 1]}.")
    if gruende:
        mehr = f" und {len(gruende) - 3} weitere" if len(gruende) > 3 else ""
        flash(f"Übersprungen: {'; '.join(gruende[:3])}{mehr}.")
    return redirect(zurueck)


def _datei(objekt) -> tuple[str, str] | None:
    """Prüfsumme und Dateiname in der Ablage, None ohne abgelegte Datei."""
    if isinstance(objekt, Rechnung):
        return (objekt.pdf_sha256, dateiname(objekt)) if objekt.pdf_sha256 else None
    beleg = objekt.beleg if isinstance(objekt, Buchung) else objekt
    return (beleg.sha256, beleg.dateiname) if isinstance(beleg, Beleg) else None


@bp.post("/gruppenaktion/dateien")
@braucht_recht(Recht.ANSEHEN)
def dateien():
    """Die Dateien der ausgewählten Belege als ZIP."""
    zurueck = sicherer_pfad(request.form.get("zurueck"), url_for("allgemein.start"))
    # Wird an send_file übergeben und dort geschlossen
    archiv = tempfile.SpooledTemporaryFile(max_size=50 * 1024 * 1024)  # noqa: SIM115
    vergeben: set[str] = set()
    with zipfile.ZipFile(archiv, "w", zipfile.ZIP_DEFLATED) as zip_:
        for typ, nr in _auswahl():
            if typ not in ("rechnung", "buchung", "beleg"):
                abort(400)
            objekt = db.session.get(TYPEN[typ], nr)
            datei = _datei(objekt) if objekt else None
            if datei is None:
                continue
            name = sauberer_name(datei[1], "Beleg")
            if name.casefold() in vergeben:
                name = f"{typ}-{nr}-{name}"
            vergeben.add(name.casefold())
            try:
                zip_.writestr(name, ablage.lies(datei[0]))
            except (ablage.AblageBeschaedigt, OSError):
                abort(500, f"Die abgelegte Datei zu „{name}“ fehlt oder wurde verändert.")
    if not vergeben:
        archiv.close()
        flash("Zur Auswahl gibt es keine Dateien. Entwürfe haben noch kein fertiges PDF.")
        return redirect(zurueck)
    archiv.seek(0)
    return send_file(
        archiv,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"steuy-Belege-{date.today():%Y-%m-%d}.zip",
    )
