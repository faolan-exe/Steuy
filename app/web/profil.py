import io

import segno
from flask import (
    Blueprint,
    Response,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_user

from app.domain.rollen import Recht
from app.extensions import db
from app.services import passkey
from app.services.anmeldung import ZuVieleVersuche, pruefe_eigenes_passwort
from app.services.mail import eingerichtet as mail_eingerichtet
from app.services.protokoll import protokolliere
from app.services.zwei_faktor import (
    ZweiFaktorFehler,
    aendere_passwort,
    bestaetige_einrichtung,
    bestaetige_mail_einrichtung,
    deaktiviere,
    einrichtungs_uri,
    neue_codes,
    offene_codes,
    offenes_geheimnis,
    starte_einrichtung,
    starte_mail_einrichtung,
)
from app.web.formulare import (
    CodeFormular,
    PasswortAendernFormular,
    PasswortBestaetigenFormular,
)
from app.web.rechte import braucht_recht
from app.web.schalter import schalter_antwort
from app.web.sitzung import bestaetigt, merke_bestaetigung
from app.web.ziel import sicherer_pfad

bp = Blueprint("profil", __name__, url_prefix="/profil")


def _qr(uri: str) -> str:
    puffer = io.BytesIO()
    segno.make_qr(uri, error="m").save(
        puffer, kind="svg", xmldecl=False, svgns=True, omitsize=True, border=4, light="#fff"
    )
    return puffer.getvalue().decode()


@bp.route("", methods=["GET", "POST"])
@braucht_recht(Recht.ANSEHEN)
def profil():
    formular = PasswortAendernFormular()
    if formular.validate_on_submit():
        try:
            aendere_passwort(current_user, formular.alt.data, formular.neu.data)
        except ZweiFaktorFehler as fehler:
            formular.alt.errors.append(str(fehler))
        else:
            # Alle anderen Sitzungen dieses Kontos sind damit beendet, diese bleibt
            login_user(current_user._get_current_object())
            hinweis = "Passwort geändert. Auf allen anderen Geräten bist du jetzt abgemeldet."
            if passkey.liste(current_user):
                hinweis += " Deine Passkeys gelten weiter: Bitte prüfe unten, ob du alle kennst."
            flash(hinweis)
            return redirect(url_for("profil.profil"))
    passkey_ok, passkey_grund = passkey.moeglich()
    return render_template(
        "profil.html",
        formular=formular,
        offene_codes=offene_codes(current_user),
        passkeys=passkey.liste(current_user),
        passkey_ok=passkey_ok,
        passkey_grund=passkey_grund,
    )


def _weiter_nach_bestaetigung(ziel: str) -> str:
    return url_for("profil.bestaetigen", weiter=ziel)


@bp.route("/bestaetigen", methods=["GET", "POST"])
def bestaetigen():
    """Passwort noch einmal eingeben, bevor ein Passkey oder die Zwei-Faktor-Anmeldung
    eingerichtet wird. Ohne @braucht_recht wie zwei_faktor (siehe zugang.py)."""
    if not current_user.is_authenticated:
        return redirect(url_for("auth.anmelden"))
    ziel = sicherer_pfad(request.values.get("weiter"), url_for("profil.profil"))
    formular = PasswortBestaetigenFormular()
    status = 200
    if formular.validate_on_submit():
        try:
            richtig = pruefe_eigenes_passwort(
                current_user, formular.passwort.data, request.remote_addr or "unbekannt"
            )
        except ZuVieleVersuche as sperre:
            formular.passwort.errors.append(str(sperre))
            status = 429
        else:
            if richtig:
                merke_bestaetigung()
                return redirect(ziel)
            formular.passwort.errors.append("Das Passwort stimmt nicht.")
    return render_template("profil_bestaetigen.html", formular=formular, weiter=ziel), status


@bp.post("/passkeys/optionen")
@braucht_recht(Recht.ANSEHEN)
def passkey_optionen():
    if not bestaetigt():
        ziel = _weiter_nach_bestaetigung(url_for("profil.profil") + "#passkeys")
        return jsonify(fehler="Bitte bestätige zuerst dein Passwort.", bestaetigen=ziel), 403
    try:
        optionen = passkey.registrierung_optionen(current_user)
    except passkey.PasskeyFehler as fehler:
        return jsonify(fehler=str(fehler)), 400
    return Response(optionen, mimetype="application/json")


@bp.post("/passkeys")
@braucht_recht(Recht.ANSEHEN)
def passkey_registrieren():
    daten = request.get_json(silent=True)
    if not isinstance(daten, dict):
        return jsonify(fehler="Ungültige Anfrage."), 400
    if not bestaetigt():
        return jsonify(fehler="Bitte bestätige zuerst dein Passwort."), 403
    try:
        neu = passkey.registrierung_abschliessen(
            current_user, daten.get("credential"), str(daten.get("name") or "")
        )
    except passkey.PasskeyFehler as fehler:
        return jsonify(fehler=str(fehler)), 400
    flash(f"Passkey „{neu.name}“ eingerichtet. Du kannst dich jetzt damit anmelden.")
    return jsonify(ok=True)


@bp.post("/passkeys/<int:passkey_id>/loeschen")
@braucht_recht(Recht.ANSEHEN)
def passkey_loeschen(passkey_id: int):
    try:
        passkey.loesche(current_user, passkey_id)
    except passkey.PasskeyFehler as fehler:
        flash(str(fehler))
    else:
        flash("Passkey entfernt.")
    return redirect(url_for("profil.profil") + "#passkeys")


@bp.route("/zwei-faktor", methods=["GET", "POST"])
def zwei_faktor():
    # Ohne @braucht_recht: muss auch bei verpflichtender 2FA erreichbar sein (siehe zugang.py)
    if not current_user.is_authenticated:
        return redirect(url_for("auth.anmelden"))
    if current_user.totp_aktiv:
        return redirect(url_for("profil.profil"))
    formular = CodeFormular()
    geheimnis = offenes_geheimnis(current_user)
    # Die Bestätigung gilt für das Anlegen des Geheimnisses. Wer den Code danach eintippt,
    # wird nicht noch einmal gefragt: Sonst entstünde ein neues Geheimnis, und der gerade
    # eingescannte Code passte nicht mehr.
    if (request.method == "GET" or not geheimnis) and not bestaetigt():
        return redirect(_weiter_nach_bestaetigung(url_for("profil.zwei_faktor")))

    if request.method == "GET" or not geheimnis:
        geheimnis, uri = starte_einrichtung(current_user)
    else:
        uri = einrichtungs_uri(geheimnis, current_user.email)
        if formular.validate_on_submit():
            try:
                codes = bestaetige_einrichtung(current_user, formular.code.data)
            except ZweiFaktorFehler as fehler:
                formular.code.errors.append(str(fehler))
            else:
                return render_template("wiederherstellungscodes.html", codes=codes)
    lesbar = " ".join(geheimnis[i : i + 4] for i in range(0, len(geheimnis), 4))
    return render_template(
        "zwei_faktor.html",
        formular=formular,
        qr=_qr(uri),
        geheimnis=lesbar,
        mail_moeglich=mail_eingerichtet(),
    )


@bp.route("/zwei-faktor/mail", methods=["GET", "POST"])
def zwei_faktor_mail():
    # Ohne @braucht_recht wie zwei_faktor: auch bei verpflichtender 2FA erreichbar
    if not current_user.is_authenticated:
        return redirect(url_for("auth.anmelden"))
    if current_user.totp_aktiv:
        return redirect(url_for("profil.profil"))
    formular = CodeFormular()
    if (request.method == "GET" or request.form.get("neu")) and not bestaetigt():
        return redirect(_weiter_nach_bestaetigung(url_for("profil.zwei_faktor_mail")))
    if request.method == "GET" or request.form.get("neu"):
        try:
            starte_mail_einrichtung(current_user)
        except ZweiFaktorFehler as fehler:
            flash(str(fehler))
            if not mail_eingerichtet():
                return redirect(url_for("profil.zwei_faktor"))
        else:
            flash(f"Code an {current_user.email} geschickt.")
        if request.method == "POST":
            return redirect(url_for("profil.zwei_faktor_mail"))
    elif formular.validate_on_submit():
        try:
            codes = bestaetige_mail_einrichtung(current_user, formular.code.data)
        except ZweiFaktorFehler as fehler:
            formular.code.errors.append(str(fehler))
        else:
            return render_template("wiederherstellungscodes.html", codes=codes)
    return render_template("zwei_faktor_mail.html", formular=formular)


@bp.post("/zwei-faktor/codes")
@braucht_recht(Recht.ANSEHEN)
def neue_wiederherstellungscodes():
    try:
        codes = neue_codes(current_user, request.form.get("passwort", ""))
    except ZweiFaktorFehler as fehler:
        flash(str(fehler))
        return redirect(url_for("profil.profil"))
    return render_template("wiederherstellungscodes.html", codes=codes)


@bp.post("/zwei-faktor/deaktivieren")
@braucht_recht(Recht.ANSEHEN)
def zwei_faktor_deaktivieren():
    try:
        deaktiviere(current_user, current_user.id, request.form.get("passwort", ""))
    except ZweiFaktorFehler as fehler:
        flash(str(fehler))
    else:
        flash("Zwei-Faktor-Anmeldung ausgeschaltet.")
    return redirect(url_for("profil.profil"))


@bp.post("/hilfe")
@braucht_recht(Recht.ANSEHEN)
def hilfe_umschalten():
    an = request.form.get("hilfe_anzeigen") == "y"
    if current_user.hilfe_anzeigen != an:
        current_user.hilfe_anzeigen = an
        protokolliere(
            "hilfe_umgeschaltet", nutzer_id=current_user.id, details={"hilfe_anzeigen": an}
        )
        db.session.commit()
    return schalter_antwort(
        "Hilfe-Fragezeichen werden angezeigt." if an else "Hilfe-Fragezeichen ausgeblendet.",
        url_for("profil.profil") + "#darstellung",
    )


@bp.post("/wochenmail")
@braucht_recht(Recht.ANSEHEN)
def wochenmail_umschalten():
    an = request.form.get("wochenmail") == "y"
    if current_user.wochenmail != an:
        current_user.wochenmail = an
        protokolliere("wochenmail_umgeschaltet", nutzer_id=current_user.id, details={"an": an})
        db.session.commit()
    return schalter_antwort(
        "Wöchentliche Zusammenfassung eingeschaltet."
        if an
        else "Wöchentliche Zusammenfassung abbestellt.",
        url_for("profil.profil") + "#email",
    )
