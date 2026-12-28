from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user

from app.domain.rollen import Recht
from app.extensions import db
from app.models import Kontakt, Rechnung
from app.services.kontakte import (
    aendere_grunddaten,
    aendere_kontakt,
    alle_tags,
    gleichnamige_kontakte,
    lege_kontakt_an,
    letzte_belege,
    setze_archiviert,
    suche_kontakte,
    typ_von,
    uebersicht,
)
from app.services.rechte import darf
from app.web.formulare import KontaktFormular, KontaktSchnellFormular, KundeFensterFormular
from app.web.rechte import braucht_recht

bp = Blueprint("kontakte", __name__, url_prefix="/kontakte")

FILTER = {"alle": "Alle", "kunden": "Kunden", "lieferanten": "Lieferanten"}


def _konto_moeglich(kontakt: Kontakt) -> bool:
    from app.services.portalabgleich import email_eindeutig

    return bool(kontakt.ist_kunde and email_eindeutig(kontakt))


def _kontakt(kontakt_id: int) -> Kontakt:
    return db.session.get(Kontakt, kontakt_id) or abort(404)


@bp.get("")
@braucht_recht(Recht.ANSEHEN)
def liste():
    filter = request.args.get("filter", "alle")
    filter = filter if filter in FILTER else "alle"
    suche = request.args.get("q", "")
    archiv = request.args.get("archiv") == "1"
    tag = request.args.get("tag", "")
    kontakte = suche_kontakte(suche, filter, archiv, tag)
    vorlage = "kontakte_zeilen.html" if request.headers.get("HX-Request") else "kontakte.html"
    return render_template(
        vorlage,
        kontakte=kontakte,
        filter=filter,
        filter_namen=FILTER,
        suche=suche,
        archiv=archiv,
        tag=tag,
        tags=alle_tags(),
    )


def _entwurf_ohne_kontakt(rechnung_id: str | None) -> Rechnung | None:
    """Rechnungsentwurf, dessen eingetippter Kunde als Kontakt gespeichert werden soll."""
    if not (rechnung_id or "").isdigit():
        return None
    rechnung = db.session.get(Rechnung, int(rechnung_id))
    if rechnung is None or not rechnung.ist_entwurf or rechnung.kontakt_id is not None:
        return None
    return rechnung


def _empfaenger(rechnung: Rechnung) -> dict:
    felder = ("name", "zusatz", "strasse", "plz", "ort", "land")
    return {f"empfaenger_{feld}": getattr(rechnung, f"empfaenger_{feld}") for feld in felder}


def _aus_empfaenger(empfaenger: dict) -> dict:
    """Vorschlag für einen neuen Kontakt aus der eingetippten Anschrift eines Belegs."""
    name = (empfaenger.get("empfaenger_name") or "").strip()
    woerter = name.split()
    # „Herr“ oder „Frau“ davor: eine Person. Sonst Firma, umstellen lässt es sich mit einem Klick.
    anrede = woerter.pop(0) if len(woerter) > 1 and woerter[0] in ("Herr", "Frau") else ""
    return {
        "art": "person" if anrede else "firma",
        "firmenname": name,
        "anrede": anrede,
        "vorname": " ".join(woerter[:-1]),
        "nachname": woerter[-1] if woerter else "",
        "typ": "kunde",
        "adresszusatz": empfaenger.get("empfaenger_zusatz"),
        "strasse": empfaenger.get("empfaenger_strasse"),
        "plz": empfaenger.get("empfaenger_plz"),
        "ort": empfaenger.get("empfaenger_ort"),
        "land": empfaenger.get("empfaenger_land") or "Deutschland",
    }


def _formularname(formular: KontaktFormular) -> str:
    if formular.art.data == "firma":
        return (formular.firmenname.data or "").strip()
    return f"{formular.vorname.data or ''} {formular.nachname.data or ''}".strip()


@bp.route("/neu", methods=["GET", "POST"])
@braucht_recht(Recht.STAMMDATEN)
def neu():
    fuer = _entwurf_ohne_kontakt(request.values.get("fuer"))
    if fuer is not None and not darf(current_user, Recht.ENTWUERFE):
        abort(403)  # den Kontakt in einen Entwurf eintragen heißt: den Entwurf ändern
    vorbelegt = _aus_empfaenger(_empfaenger(fuer)) if fuer and request.method == "GET" else None
    formular = KontaktFormular(data=vorbelegt) if vorbelegt else KontaktFormular()
    doppelte = []
    if formular.validate_on_submit():
        doppelte = gleichnamige_kontakte(_formularname(formular))
        if not doppelte or request.form.get("doppelt_ok"):
            kontakt = lege_kontakt_an(formular.daten, current_user.id)
            if fuer is not None:
                fuer.kontakt_id = kontakt.id
                db.session.commit()
                flash(f"{kontakt.name} wurde angelegt und mit dem Entwurf verbunden.")
                return redirect(url_for("rechnungen.bearbeiten", rechnung_id=fuer.id))
            flash(f"{kontakt.name} wurde angelegt.")
            return redirect(url_for("kontakte.detail", kontakt_id=kontakt.id))
    return render_template(
        "kontakt_formular.html",
        formular=formular,
        kontakt=None,
        doppelte=doppelte,
        fuer=fuer,
        tags=alle_tags(),
    )


@bp.post("/fenster")
@braucht_recht(Recht.STAMMDATEN)
def fenster():
    """Fenster „Kunde anlegen“ im Beleg, vorbelegt mit der schon eingetippten Anschrift."""
    empfaenger = request.form.to_dict()
    wert = empfaenger.get("kontakt_id", "")
    gewaehlt = db.session.get(Kontakt, int(wert)) if wert.isdecimal() else None
    if gewaehlt and gewaehlt.briefname == (empfaenger.get("empfaenger_name") or "").strip():
        empfaenger = {}  # das ist die Anschrift des gewählten Kunden, nicht die des neuen
    formular = KundeFensterFormular(formdata=None, data=_aus_empfaenger(empfaenger))
    return render_template(
        "kunde_fenster.html", formular=formular, doppelte=[], angelegt=None, tags=alle_tags()
    )


@bp.post("/fenster/anlegen")
@braucht_recht(Recht.STAMMDATEN)
def fenster_anlegen():
    formular = KundeFensterFormular()
    doppelte, name, angelegt = [], "", None
    if formular.validate_on_submit():
        name = _formularname(formular)
        # „Trotzdem anlegen“ gilt nur für den Namen, zu dem die Warnung stand
        if request.form.get("doppelt_ok") != name:
            doppelte = gleichnamige_kontakte(name)
        if not doppelte:
            angelegt = lege_kontakt_an({**formular.daten, "typ": "kunde"}, current_user.id)
    return render_template(
        "kunde_fenster.html",
        formular=formular,
        doppelte=doppelte,
        name=name,
        angelegt=angelegt,
        tags=alle_tags(),
    )


@bp.get("/<int:kontakt_id>")
@braucht_recht(Recht.ANSEHEN)
def detail(kontakt_id: int):
    kontakt = _kontakt(kontakt_id)
    return render_template(
        "kontakt.html",
        kontakt=kontakt,
        typ=typ_von(kontakt),
        u=uebersicht(kontakt),
        konto_moeglich=_konto_moeglich(kontakt),
    )


def _spalte(kontakt: Kontakt, formular: KontaktSchnellFormular | None, meldung: str = "") -> str:
    u = uebersicht(kontakt)
    return render_template(
        "kontakt_spalte.html",
        k=kontakt,
        u=u,
        letzte=letzte_belege(u),
        formular=formular,
        meldung=meldung,
    )


@bp.get("/<int:kontakt_id>/vorschau-spalte")
@braucht_recht(Recht.ANSEHEN)
def vorschau_spalte(kontakt_id: int):
    """Übersicht für die Spalte neben der Liste (vorschau.js)."""
    kontakt = _kontakt(kontakt_id)
    if not request.headers.get("HX-Request"):
        return redirect(url_for("kontakte.detail", kontakt_id=kontakt.id))
    aendern = darf(current_user, Recht.STAMMDATEN)
    return _spalte(kontakt, KontaktSchnellFormular(kontakt) if aendern else None)


@bp.post("/<int:kontakt_id>/schnell")
@braucht_recht(Recht.STAMMDATEN)
def schnell(kontakt_id: int):
    """Grunddaten aus der Spalte neben der Liste ändern."""
    kontakt = _kontakt(kontakt_id)
    formular = KontaktSchnellFormular(kontakt)
    if not formular.validate_on_submit():
        return _spalte(kontakt, formular)
    aenderungen = aendere_grunddaten(kontakt, formular.data, current_user.id)
    meldung = "Gespeichert." if aenderungen else "Keine Änderungen."
    if not request.headers.get("HX-Request"):
        flash(meldung)
        return redirect(url_for("kontakte.detail", kontakt_id=kontakt.id))
    # Die Liste links lädt sich danach neu (vorschau.js)
    return _spalte(kontakt, KontaktSchnellFormular(kontakt), meldung), {"HX-Trigger": "liste-neu"}


@bp.route("/<int:kontakt_id>/bearbeiten", methods=["GET", "POST"])
@braucht_recht(Recht.STAMMDATEN)
def bearbeiten(kontakt_id: int):
    kontakt = _kontakt(kontakt_id)
    formular = KontaktFormular.fuer(kontakt, typ=typ_von(kontakt))
    if formular.validate_on_submit():
        aenderungen = aendere_kontakt(kontakt, formular.daten, current_user.id)
        flash("Gespeichert." if aenderungen else "Keine Änderungen.")
        return redirect(url_for("kontakte.detail", kontakt_id=kontakt.id))
    return render_template(
        "kontakt_formular.html", formular=formular, kontakt=kontakt, tags=alle_tags()
    )


@bp.post("/<int:kontakt_id>/archivieren")
@braucht_recht(Recht.STAMMDATEN)
def archivieren(kontakt_id: int):
    kontakt = _kontakt(kontakt_id)
    setze_archiviert(kontakt, not kontakt.archiviert, current_user.id)
    flash(f"{kontakt.name} wurde {'archiviert' if kontakt.archiviert else 'wiederhergestellt'}.")
    return redirect(url_for("kontakte.detail", kontakt_id=kontakt.id))
