"""Getrenntes Kundenportal: Verbindung einstellen, Zahlungsmeldungen und Anfragen der Kunden.

Die Kundenseiten selbst liegen nicht hier, sondern im eigenen Dienst steuy-Kundenportal
(docs/kundenportal-dienst.md). steuy schiebt freigegebene Belege dorthin und holt ab, was Kunden
tun.
"""

import re

from flask import Blueprint, Response, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user

from app.domain.rollen import Recht
from app.extensions import db
from app.models import Kontakt, Kundenanfrage, Kundenlink, Rechnung, Zahlungsmeldung
from app.services import ablage, portalabgleich
from app.services.einrichtung import aktuelles_gewerbe
from app.services.portalabgleich import PortalFehler
from app.web.formulare import PortalFormular
from app.web.rechte import braucht_recht
from app.web.sitzung import braucht_bestaetigung
from app.web.ziel import sicherer_pfad

bp = Blueprint("portal", __name__)
VERSION = re.compile(r"[0-9A-Za-z.+-]{1,20}")


@bp.route("/einstellungen/kundenportal", methods=["GET", "POST"])
@braucht_recht(Recht.EINSTELLUNGEN)
# Wer Adresse oder Schlüssel ändert, lenkt die Belege aller Kunden auf einen anderen Rechner:
# nur mit frisch bestätigtem Passwort
@braucht_bestaetigung()
def einstellungen():
    gewerbe = aktuelles_gewerbe()
    formular = PortalFormular(obj=gewerbe)
    if request.method == "GET":
        formular.portal_schluessel.data = ""
    if formular.validate_on_submit():
        try:
            geaendert = portalabgleich.speichere_einstellungen(
                gewerbe, formular.data, current_user.id
            )
        except PortalFehler as fehler:
            db.session.rollback()
            formular.portal_adresse.errors = [*formular.portal_adresse.errors, str(fehler)]
        else:
            flash("Gespeichert." if geaendert else "Keine Änderungen.")
            if "portal_nicht_geleert" in geaendert:
                flash(
                    "Achtung: Das bisherige Kundenportal ließ sich nicht leeren. Dort liegen die "
                    "Belege und Kundenkonten noch, und Links dorthin funktionieren weiter. "
                    "Schalte das Portal selbst ab oder setze es neu auf."
                )
            if "portal_leeren_spaeter" in geaendert:
                flash(
                    "Das Kundenportal ließ sich gerade nicht leeren (nicht erreichbar, oder ein "
                    "Abgleich lief noch). Links dorthin funktionieren vorerst weiter. steuy "
                    "leert das Portal, bevor es das nächste Mal etwas überträgt."
                )
            return redirect(url_for("portal.einstellungen"))
    return render_template(
        "portal_einstellungen.html",
        formular=formular,
        g_=gewerbe,
        eingerichtet=portalabgleich.eingerichtet(gewerbe),
        verbunden=portalabgleich.verbunden(gewerbe),
        standard_datenschutz=portalabgleich.standard_datenschutz(gewerbe),
        konten=db.session.scalar(
            db.select(db.func.count())
            .select_from(Kontakt)
            .where(Kontakt.portal_konto_seit.is_not(None))
        ),
    )


@bp.post("/einstellungen/kundenportal/pruefen")
@braucht_recht(Recht.EINSTELLUNGEN)
def pruefen():
    try:
        with portalabgleich.frist(10):
            zustand = portalabgleich.zustand()
    except PortalFehler as fehler:
        flash(f"Verbindung fehlgeschlagen: {fehler}")
    else:
        version = zustand.get("version")
        version = version if type(version) is str and VERSION.fullmatch(version) else "?"
        flash(
            f"Verbindung klappt. Kundenportal Version {version}, dort liegen "
            f"{_zahl(zustand, 'belege')} Belege und {_zahl(zustand, 'konten')} Kundenkonten."
        )
        if zustand.get("proxy_vermutet") is True:
            flash(
                "Hinweis: Vor dem Portal steht vermutlich ein Reverse Proxy, der dort nicht "
                "eingetragen ist. Alle Besucher teilen sich dann die Bremsen. Auf dem Rechner "
                "des Portals: PORTAL_PROXY_ADRESSE=<Adresse des Proxys> sh "
                "scripts/webserver-einrichten.sh"
            )
    return redirect(url_for("portal.einstellungen"))


def _zahl(daten: dict, feld: str) -> int:
    wert = daten.get(feld)
    return wert if type(wert) is int and 0 <= wert < 10**9 else 0


@bp.post("/einstellungen/kundenportal/abgleich")
@braucht_recht(Recht.EINSTELLUNGEN)
def abgleich():
    alles = request.form.get("alles") == "1"
    try:
        if alles:
            # Nur die Belege neu übertragen. Die Ereignisse laufen weiter, wo sie stehen:
            # Sonst kämen Meldungen der Kunden ein zweites Mal an.
            portalabgleich.vergiss_stand(aktuelles_gewerbe(), von_hand=True)
            db.session.commit()
        # Höchstens eine halbe Minute. Was dann noch fehlt, überträgt der Dauerlauf.
        with portalabgleich.frist(30):
            ergebnis = portalabgleich.gleiche_ab()
    except PortalFehler as fehler:
        flash(f"Abgleich nicht abgeschlossen: {fehler}")
    else:
        flash(f"Abgleich fertig: {ergebnis.text()}.")
        for problem in ergebnis.probleme[:5]:
            flash(problem)
    return redirect(url_for("portal.einstellungen"))


# ---------- Zahlungsmeldungen ----------


@bp.post("/rechnungen/<int:rechnung_id>/zahlungsmeldung/<int:meldung_id>/verwerfen")
@braucht_recht(Recht.ZAHLUNGEN)
def meldung_verwerfen(rechnung_id: int, meldung_id: int):
    meldung = db.session.get(Zahlungsmeldung, meldung_id)
    if meldung is None or meldung.rechnung_id != rechnung_id:
        abort(404)
    try:
        portalabgleich.verwirf_meldung(meldung, current_user.id)
    except PortalFehler as fehler:
        flash(str(fehler))
    else:
        flash("Verworfen. Der Kunde sieht im Portal, dass die Zahlung nicht gefunden wurde.")
    return redirect(
        sicherer_pfad(
            request.form.get("zurueck"),
            url_for("rechnungen.detail", rechnung_id=rechnung_id) + "#zahlungen",
        )
    )


# ---------- Unterschrift des Kunden ----------


@bp.get("/rechnungen/<int:rechnung_id>/unterschrift")
@braucht_recht(Recht.ANSEHEN)
def unterschrift(rechnung_id: int):
    rechnung = db.session.get(Rechnung, rechnung_id) or abort(404)
    link = db.session.execute(
        db.select(Kundenlink)
        .where(Kundenlink.rechnung_id == rechnung.id, Kundenlink.unterschrift_sha256.is_not(None))
        .order_by(Kundenlink.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    if link is None:
        abort(404)
    try:
        inhalt = ablage.lies(link.unterschrift_sha256)
    except (ablage.AblageBeschaedigt, OSError):
        abort(404)
    # Das Bild hat steuy selbst neu geschrieben (portalabgleich._lies_unterschrift)
    return Response(
        inhalt,
        mimetype="image/png",
        headers={
            "Content-Disposition": f'inline; filename="unterschrift-{rechnung.id}.png"',
            "Cache-Control": "private, max-age=3600",
        },
    )


# ---------- Anfragen aus dem Kundenkonto ----------


@bp.get("/angebote/anfragen")
@braucht_recht(Recht.ANSEHEN)
def anfragen():
    return render_template(
        "anfragen.html",
        anfragen=portalabgleich.anfragen(),
        verbunden=portalabgleich.verbunden(),
    )


@bp.post("/angebote/anfragen/<int:anfrage_id>/erledigt")
@braucht_recht(Recht.ENTWUERFE)
def anfrage_erledigt(anfrage_id: int):
    anfrage = db.session.get(Kundenanfrage, anfrage_id) or abort(404)
    portalabgleich.erledige_anfrage(
        anfrage, current_user.id, erledigt=request.form.get("offen") != "1"
    )
    return redirect(sicherer_pfad(request.form.get("zurueck"), url_for("portal.anfragen")))


# ---------- Kundenkonto am Kontakt ----------


@bp.post("/kontakte/<int:kontakt_id>/kundenkonto")
@braucht_recht(Recht.STAMMDATEN)
def kundenkonto(kontakt_id: int):
    kontakt = db.session.get(Kontakt, kontakt_id) or abort(404)
    sperren = request.form.get("sperren") == "1"
    portalabgleich.sperre_konto(kontakt, sperren, current_user.id)
    flash(
        "Kundenkonto gesperrt. Beim nächsten Abgleich endet es im Portal."
        if sperren
        else "Dieser Kunde darf wieder ein Kundenkonto anlegen."
    )
    return redirect(url_for("kontakte.detail", kontakt_id=kontakt.id))
