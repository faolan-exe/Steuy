"""KI: Einstellungen, Belege auslesen lassen und die Chat-Hilfe."""

import json

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    stream_with_context,
    url_for,
)
from flask_login import current_user

from app.domain.rollen import Recht
from app.extensions import db
from app.models import Beleg
from app.services import ki, ki_belege, ki_chat
from app.services.einrichtung import aktuelles_gewerbe
from app.services.rechte import darf
from app.web.rechte import braucht_recht

bp = Blueprint("ki", __name__)


# ---------- Einstellungen ----------


@bp.route("/einstellungen/ki", methods=["GET", "POST"])
@braucht_recht(Recht.EINSTELLUNGEN)
def einstellungen():
    fehler = None
    if request.method == "POST":
        try:
            geaendert = ki.speichere(
                {
                    "schluessel": request.form.get("schluessel"),
                    "loeschen": request.form.get("loeschen") == "y",
                    "modell": request.form.get("modell"),
                    "belege": request.form.get("belege") == "y",
                    "chat": request.form.get("chat") == "y",
                },
                current_user.id,
            )
        except ki.KiFehler as f:
            db.session.rollback()
            fehler = str(f)
        else:
            if "schluessel" in geaendert:
                # Gleich prüfen, damit ein falscher Schlüssel nicht erst beim Beleg auffällt
                try:
                    flash(f"Gespeichert. Verbindung steht, {ki.teste()} ist bereit.")
                except ki.KiFehler as f:
                    flash(f"Gespeichert, aber die Prüfung schlug fehl: {f}")
            else:
                flash("Gespeichert." if geaendert else "Keine Änderungen.")
            return redirect(url_for("ki.einstellungen"))
    return (
        render_template(
            "ki_einstellungen.html",
            g_=aktuelles_gewerbe(),
            modelle=ki.MODELLE,
            modell=ki.modell(),
            fehler=fehler,
        ),
        422 if fehler else 200,
    )


@bp.post("/einstellungen/ki/test")
@braucht_recht(Recht.EINSTELLUNGEN)
def test():
    try:
        flash(f"Verbindung steht, {ki.teste()} ist bereit.")
    except ki.KiFehler as fehler:
        flash(f"Prüfung fehlgeschlagen: {fehler}")
    return redirect(url_for("ki.einstellungen"))


# ---------- Belege ----------


@bp.get("/belege/<int:beleg_id>/ki")
@braucht_recht(Recht.ANSEHEN)
def beleg_stand(beleg_id: int):
    beleg = db.session.get(Beleg, beleg_id) or abort(404)
    return jsonify(status=beleg.ki_status, fehler=beleg.ki_fehler)


@bp.post("/belege/<int:beleg_id>/ki")
@braucht_recht(Recht.BELEGE)
def beleg_lesen(beleg_id: int):
    beleg = db.session.get(Beleg, beleg_id) or abort(404)
    if beleg.verbucht:
        flash("Zu diesem Beleg gibt es schon eine Buchung.")
        return redirect(url_for("belege.beleg", beleg_id=beleg.id))
    try:
        ki_belege.stelle_an(beleg)
    except ki.KiFehler as fehler:
        flash(str(fehler))
    else:
        ki_belege.starte_im_hintergrund(current_app._get_current_object())
    return redirect(url_for("belege.beleg", beleg_id=beleg.id))


# ---------- Chat-Hilfe ----------


@bp.post("/chat-hilfe")
@braucht_recht(Recht.ANSEHEN)
def chat():
    daten = request.get_json(silent=True)
    if not isinstance(daten, dict):
        return jsonify(fehler="Ungültige Anfrage."), 400
    if not ki.chat_an():
        return jsonify(fehler="Die Chat-Hilfe ist nicht eingerichtet."), 409
    try:
        verlauf = ki_chat.lies_verlauf(daten.get("verlauf"))
    except ki.KiFehler as fehler:
        return jsonify(fehler=str(fehler)), 400
    # Nur der Pfad: In der Abfrage dahinter können Suchwörter mit Namen stehen
    seite = str(daten.get("seite") or "/").split("?")[0].split("#")[0][:200]
    seite = seite if seite.startswith("/") and seite.isprintable() else "/"

    def zeilen():
        for teil in ki_chat.antworte(verlauf, seite):
            yield json.dumps(teil, ensure_ascii=False) + "\n"
        yield json.dumps({"fertig": True}) + "\n"

    return Response(
        stream_with_context(zeilen()),
        mimetype="application/x-ndjson",
        # nginx soll die Antwort nicht sammeln, sondern durchreichen
        headers={"X-Accel-Buffering": "no"},
    )


def registriere(app) -> None:
    @app.context_processor
    def fuer_templates():
        """Stand der Chat-Hilfe für das Symbol unten rechts."""
        if not getattr(current_user, "is_authenticated", False):
            return {}
        return {
            "chat_hilfe": {
                "bereit": ki.chat_an(),
                "schluessel": ki.schluessel_da(),
                "einrichten": darf(current_user, Recht.EINSTELLUNGEN),
            }
        }
