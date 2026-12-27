import time

from flask import (
    Blueprint,
    Response,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, logout_user

from app.extensions import db
from app.models import Nutzer
from app.services import passkey
from app.services.anmeldung import (
    ZuVieleVersuche,
    protokolliere_abmeldung,
    pruefe_anmeldung,
    pruefe_zweiten_faktor,
)
from app.services.zwei_faktor import ZweiFaktorFehler, sende_mail_code
from app.web import geraet
from app.web.formulare import AnmeldeFormular, CodeFormular
from app.web.sitzung import melde_an
from app.web.ziel import sicherer_pfad

bp = Blueprint("auth", __name__)


def sicheres_ziel(ziel: str | None) -> str:
    """Nur relative Pfade dieser App, keine Weiterleitung auf fremde Seiten."""
    return sicherer_pfad(ziel, url_for("allgemein.start"))


def _anmeldeseite(formular, fehler):
    # Geht ein Passkey unter dieser Adresse nicht (http, IP-Adresse), sagt die Seite gleich warum,
    # statt einen Knopf zu zeigen, der nur einen Fehler bringt.
    passkey_ok, passkey_grund = passkey.moeglich()
    return render_template(
        "anmelden.html",
        formular=formular,
        fehler=fehler,
        passkey_ok=passkey_ok,
        passkey_grund=passkey_grund,
    )


@bp.route("/anmelden", methods=["GET", "POST"])
def anmelden():
    if current_user.is_authenticated:
        return redirect(url_for("allgemein.start"))

    formular = AnmeldeFormular()
    fehler = None
    if formular.validate_on_submit():
        try:
            nutzer = pruefe_anmeldung(
                formular.email.data,
                formular.passwort.data,
                request.remote_addr or "unbekannt",
                geraet.kennung_fuer(formular.email.data),
            )
        except ZuVieleVersuche as sperre:
            return _anmeldeseite(formular, str(sperre)), 429
        if nutzer and nutzer.totp_aktiv:
            session.clear()
            session["zweiter_faktor"] = {
                "id": nutzer.id,
                "stand": nutzer.sitzung_version or 0,
                "bis": time.time() + 300,
                "ziel": sicheres_ziel(request.args.get("next")),
            }
            if nutzer.zwei_faktor_art == "mail":
                _mail_code_senden(nutzer)
            return redirect(url_for("auth.zweiter_faktor"))
        if nutzer:
            melde_an(nutzer)
            return geraet.merke(redirect(sicheres_ziel(request.args.get("next"))), nutzer)
        fehler = "E-Mail oder Passwort ist falsch."
        # Eingaben bleiben stehen, der Cursor steht im Passwortfeld zum Korrigieren
        formular.passwort.render_kw = {**formular.passwort.render_kw, "autofocus": True}

    return _anmeldeseite(formular, fehler)


def _mail_code_senden(nutzer: Nutzer) -> None:
    try:
        sende_mail_code(nutzer)
    except ZweiFaktorFehler as fehler:
        flash(str(fehler))
    else:
        flash(f"Code an {nutzer.email} geschickt.")


def _offener_nutzer() -> tuple[dict | None, Nutzer | None]:
    offen = session.get("zweiter_faktor")
    if not offen or offen.get("bis", 0) < time.time():
        session.pop("zweiter_faktor", None)
        return None, None
    nutzer = db.session.get(Nutzer, offen["id"])
    # Auch ein halb fertiger Anmeldeschritt endet, wenn inzwischen das Passwort geändert wurde
    veraltet = nutzer is not None and offen.get("stand", 0) != (nutzer.sitzung_version or 0)
    if not nutzer or not nutzer.is_active or veraltet:
        session.clear()
        return None, None
    return offen, nutzer


@bp.post("/anmelden/code/neu")
def code_neu_senden():
    offen, nutzer = _offener_nutzer()
    if not nutzer:
        return redirect(url_for("auth.anmelden"))
    if nutzer.zwei_faktor_art == "mail":
        _mail_code_senden(nutzer)
    return redirect(url_for("auth.zweiter_faktor"))


@bp.route("/anmelden/code", methods=["GET", "POST"])
def zweiter_faktor():
    offen, nutzer = _offener_nutzer()
    if not nutzer:
        return redirect(url_for("auth.anmelden"))

    formular = CodeFormular()
    fehler = None
    if formular.validate_on_submit():
        try:
            gueltig = pruefe_zweiten_faktor(
                nutzer,
                formular.code.data,
                request.remote_addr or "unbekannt",
                geraet.kennung_fuer(nutzer.email),
            )
        except ZuVieleVersuche as sperre:
            return render_template(
                "zweiter_faktor.html", formular=formular, fehler=str(sperre), nutzer=nutzer
            ), 429
        if gueltig:
            ziel = offen.get("ziel") or url_for("allgemein.start")
            melde_an(nutzer)
            return geraet.merke(redirect(ziel), nutzer)
        fehler = "Der Code stimmt nicht."
    return render_template("zweiter_faktor.html", formular=formular, fehler=fehler, nutzer=nutzer)


@bp.post("/anmelden/passkey/optionen")
def passkey_optionen():
    if current_user.is_authenticated:
        return jsonify(fehler="Du bist schon angemeldet."), 400
    try:
        optionen = passkey.anmeldung_optionen()
    except passkey.PasskeyFehler as fehler:
        return jsonify(fehler=str(fehler)), 400
    return Response(optionen, mimetype="application/json")


@bp.post("/anmelden/passkey")
def passkey_anmelden():
    daten = request.get_json(silent=True)
    if not isinstance(daten, dict):
        return jsonify(fehler="Ungültige Anfrage."), 400
    try:
        nutzer = passkey.anmeldung_pruefen(daten.get("credential"))
    except passkey.PasskeyFehler as fehler:
        return jsonify(fehler=str(fehler)), 400
    melde_an(nutzer, mit_passkey=True)
    return geraet.merke(jsonify(ok=True, ziel=sicheres_ziel(daten.get("ziel"))), nutzer)


@bp.post("/abmelden")
def abmelden():
    if current_user.is_authenticated:
        # Abmelden gilt überall: Auch eine kopierte Sitzung dieses Kontos endet damit.
        current_user.beende_sitzungen()
        protokolliere_abmeldung(current_user.id)
    logout_user()
    session.clear()
    return redirect(url_for("auth.anmelden"))
