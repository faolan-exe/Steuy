import hmac
from datetime import UTC, date, datetime

from flask import (
    Blueprint,
    abort,
    current_app,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from app.services.einrichtung import grenze, ist_eingerichtet, richte_ein
from app.web.formulare import EinrichtungFormular
from app.web.nur_https import ist_intern
from app.web.sitzung import melde_an

bp = Blueprint("einrichtung", __name__)

FREI = "einrichtung_frei"
WEITERGEREICHT = ("X-Forwarded-For", "X-Real-IP", "Forwarded")


def von_innen() -> bool:
    """Ob die Anfrage aus dem eigenen Netz kommt. Im Zweifel nein: Kommt sie sichtbar über
    einen Proxy, von dem steuy nichts weiß (PROXY_ANZAHL=0), ist die Adresse die des Proxys
    und sagt nichts über den Besucher."""
    konfig = current_app.config
    if not konfig.get("PROXY_ANZAHL") and any(request.headers.get(k) for k in WEITERGEREICHT):
        return False
    return ist_intern(request.remote_addr, konfig.get("INTERNE_NETZE", ""))


MIN_CODE = 16


def _code() -> str:
    """Der Einrichtungscode, wenn er lang genug ist. Ein kurzer ließe sich erraten."""
    code = (current_app.config.get("EINRICHTUNGS_CODE") or "").strip()
    return code if len(code) >= MIN_CODE else ""


def _marke(code: str) -> str:
    """Was in der Sitzung steht, wenn der Code bestätigt wurde: an genau diesen Code gebunden."""
    from app.services.anmeldung import _hash

    return _hash(code, "einrichtung-frei") if code else "ohne-code-nicht-moeglich"


def _code_pruefen() -> tuple[bool, str | None]:
    """Einrichtung von außerhalb nur mit dem Code aus der .env (EINRICHTUNGS_CODE)."""
    from app.extensions import db
    from app.services.anmeldung import _fehlversuche, _hash, _merke, absender_hash

    erwartet = _code()
    eingabe = request.form.get("einrichtungscode", "")
    if not eingabe:
        return False, None
    jetzt = datetime.now(UTC)
    schluessel = _hash("code", "einrichtung")
    if len(_fehlversuche(jetzt, email_hash=schluessel)) >= 10:
        return False, "Zu viele falsche Codes. Bitte in 15 Minuten erneut versuchen."
    richtig = bool(erwartet) and hmac.compare_digest(eingabe.strip().encode(), erwartet.encode())
    _merke(schluessel, absender_hash(request.remote_addr, bereich="einrichtung"), richtig, jetzt)
    db.session.commit()
    return richtig, None if richtig else "Der Code stimmt nicht."


@bp.route("/einrichtung", methods=["GET", "POST"])
def einrichten():
    if ist_eingerichtet():
        abort(404)

    # Wer zuerst einrichtet, wird Admin. Aus dem Internet darf das nicht jeder sein, der eine
    # frische (oder geleerte) Installation findet. Ist ein Code gesetzt oder eine öffentliche
    # https-Adresse eingetragen, gilt der Code immer: Hinter einem Proxy, der nichts über den
    # Besucher meldet, sähe sonst jeder wie ein Rechner aus dem eigenen Netz aus.
    code = _code()
    oeffentlich = current_app.config.get("BASIS_URL", "").startswith("https://")
    if (code or oeffentlich or not von_innen()) and session.get(FREI) != _marke(code):
        code_gesetzt = bool(code)
        fehler = None
        if code_gesetzt and request.method == "POST" and "einrichtungscode" in request.form:
            richtig, fehler = _code_pruefen()
            if richtig:
                session[FREI] = _marke(code)
                return redirect(url_for("einrichtung.einrichten"))
        return (
            render_template("einrichtung_gesperrt.html", code_gesetzt=code_gesetzt, fehler=fehler),
            403,
        )

    formular = EinrichtungFormular()
    if formular.validate_on_submit():
        admin = richte_ein(
            formular.data,
            formular.admin_name.data,
            formular.admin_email.data,
            formular.passwort.data,
            erfahrung=formular.erfahrung.data,
            kennt_steuy=formular.kennt_steuy.data == "ja",
        )
        melde_an(admin)
        return redirect(url_for("rundgang.entscheidung"))

    return render_template("einrichtung.html", formular=formular, grenze=grenze(date.today().year))
