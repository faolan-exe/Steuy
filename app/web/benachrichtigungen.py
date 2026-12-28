"""Benachrichtigungen lesen und abhaken: Karte auf dem Dashboard und eigene Seite."""

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user

from app.domain.rollen import Recht
from app.extensions import db
from app.models import Benachrichtigung, Kontakt, Kundenanfrage, Rechnung
from app.services import benachrichtigungen as dienst
from app.services.rechte import darf
from app.web.rechte import braucht_recht

bp = Blueprint("benachrichtigungen", __name__, url_prefix="/benachrichtigungen")

AUF_DEM_DASHBOARD = 5
JE_SEITE = 30


def _seite_nr() -> int:
    wert = request.values.get("seite", "1")
    return min(int(wert), 10_000) if wert.isdecimal() and len(wert) < 6 and int(wert) else 1


def _inhalt(ansicht: str) -> dict:
    """`ansicht`: dashboard, neu oder alle."""
    if ansicht == "dashboard":
        daten = dienst.postfach(current_user, True, AUF_DEM_DASHBOARD)
        seite = 1
    else:
        seite = _seite_nr()
        daten = dienst.postfach(current_user, ansicht == "neu", JE_SEITE, (seite - 1) * JE_SEITE)
    return {"postfach": daten, "ansicht": ansicht, "seite": seite}


def fuer_dashboard() -> dict:
    return _inhalt("dashboard")


def _ansicht(wert: str | None) -> str:
    return wert if wert in ("dashboard", "alle") else "neu"


def _nach_aktion():
    """Mit HTMX nur die Liste austauschen, sonst zurück auf die Seite, von der es kam."""
    ansicht = _ansicht(request.form.get("ansicht"))
    if request.headers.get("HX-Request"):
        return render_template("benachrichtigungen_teil.html", **_inhalt(ansicht))
    if ansicht == "dashboard":
        return redirect(url_for("allgemein.start"))
    return redirect(url_for("benachrichtigungen.seite", ansicht=ansicht, seite=_seite_nr()))


def _meldung(meldung_id: int) -> Benachrichtigung:
    return db.session.get(Benachrichtigung, meldung_id) or abort(404)


@bp.get("")
@braucht_recht(Recht.ANSEHEN)
def seite():
    ansicht = "alle" if request.args.get("ansicht") == "alle" else "neu"
    return render_template("benachrichtigungen.html", **_inhalt(ansicht))


def _ziel(meldung: Benachrichtigung) -> str | None:
    """Wohin ein Klick führt. Gibt es den Beleg oder Kontakt nicht mehr, bleibt es beim Postfach."""
    worauf = dienst.ARTEN.get(meldung.art, (None, None, None))[2]
    nr = meldung.objekt_id
    if worauf == "portal":
        if darf(current_user, Recht.EINSTELLUNGEN):
            return url_for("portal.einstellungen")
        return None
    if nr is None:
        return None
    if worauf == "rechnung" and db.session.get(Rechnung, nr):
        return url_for("rechnungen.detail", rechnung_id=nr)
    if worauf == "kontakt" and db.session.get(Kontakt, nr):
        return url_for("kontakte.detail", kontakt_id=nr)
    if worauf == "anfrage" and db.session.get(Kundenanfrage, nr):
        return url_for("portal.anfragen") + f"#anfrage-{nr}"
    return None


@bp.get("/<int:meldung_id>")
@braucht_recht(Recht.ANSEHEN)
def oeffnen(meldung_id: int):
    """Zum Beleg, Kontakt oder zur Anfrage. Wer das öffnet, hat die Meldung gelesen."""
    meldung = _meldung(meldung_id)
    ziel = _ziel(meldung)
    dienst.markiere_gelesen(current_user, meldung.id)
    return redirect(ziel or url_for("benachrichtigungen.seite", ansicht="alle"))


@bp.post("/<int:meldung_id>/gelesen")
@braucht_recht(Recht.ANSEHEN)
def gelesen(meldung_id: int):
    meldung = _meldung(meldung_id)
    if request.form.get("neu") == "1":
        dienst.markiere_ungelesen(current_user, meldung.id)
    else:
        dienst.markiere_gelesen(current_user, meldung.id)
    return _nach_aktion()


@bp.post("/gelesen")
@braucht_recht(Recht.ANSEHEN)
def alle_gelesen():
    bis = request.form.get("bis_id", "")
    if not (bis.isdecimal() and len(bis) < 10):
        abort(400)
    dienst.markiere_alle_gelesen(current_user, int(bis))
    return _nach_aktion()
