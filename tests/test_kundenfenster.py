"""„Kunde anlegen“ als Fenster im Beleg: Eingetipptes übernehmen, danach auswählen."""

import re

import pytest

from app.models import Kontakt, Rechnung
from app.services.kontakte import lege_kontakt_an
from tests.conftest import ADMIN_PASSWORT, neuer_nutzer
from tests.test_rechnungen import bank, entwurf, kunde  # noqa: F401

FENSTER = "/kontakte/fenster"
ANLEGEN = "/kontakte/fenster/anlegen"
HTMX = {"HX-Request": "true"}
MUSTER = {
    "art": "firma",
    "firmenname": "Beispiel Bau GmbH",
    "adresszusatz": "Hinterhaus",
    "strasse": "Musterweg 5",
    "plz": "12345",
    "ort": "Musterstadt",
    "land": "Deutschland",
}


def text(antwort) -> str:
    return antwort.get_data(as_text=True)


def wert(seite: str, name: str) -> str:
    feld = re.search(rf'<input[^>]*\bname="{name}"[^>]*>', seite).group(0)
    treffer = re.search(r'value="([^"]*)"', feld)
    return treffer.group(1) if treffer else ""


def gewaehlte_art(seite: str) -> str:
    return re.search(r'<input checked[^>]*name="art"[^>]*value="(\w+)"', seite).group(1)


def test_knopf_in_rechnung_und_wiederkehrender_vorlage(angemeldet, entwurf):  # noqa: F811
    vorlage = angemeldet.post("/wiederkehrend/neu", follow_redirects=True)
    for antwort in (angemeldet.get(f"/rechnungen/{entwurf.id}/bearbeiten"), vorlage):
        seite = text(antwort)
        assert f'hx-post="{FENSTER}"' in seite
        # Das Fenster hat ein eigenes Formular und darf nicht im Formular des Belegs stehen
        assert seite.index('id="kundenfenster"') > seite.index("</form>", seite.index("kunde-anle"))
        assert "js/kundenfenster.js" in seite


def test_eingetipptes_steht_im_fenster(angemeldet, session):
    seite = text(
        angemeldet.post(
            FENSTER,
            data={
                "empfaenger_name": "Beispiel Bau GmbH",
                "empfaenger_zusatz": "Hinterhaus",
                "empfaenger_strasse": "Musterweg 5",
                "empfaenger_plz": "12345",
                "empfaenger_ort": "Musterstadt",
                "empfaenger_land": "Österreich",
            },
            headers=HTMX,
        )
    )
    assert gewaehlte_art(seite) == "firma"
    assert wert(seite, "firmenname") == "Beispiel Bau GmbH"
    assert wert(seite, "adresszusatz") == "Hinterhaus"
    assert wert(seite, "strasse") == "Musterweg 5"
    assert (wert(seite, "plz"), wert(seite, "ort")) == ("12345", "Musterstadt")
    assert wert(seite, "land") == "Österreich"
    assert "feldfehler" not in seite
    assert session.query(Kontakt).count() == 0  # Öffnen legt noch nichts an


def test_anrede_ergibt_eine_person(angemeldet):
    daten = {"empfaenger_name": "Frau Erika Maria Muster"}
    seite = text(angemeldet.post(FENSTER, data=daten, headers=HTMX))
    assert gewaehlte_art(seite) == "person"
    assert wert(seite, "anrede") == "Frau"
    assert wert(seite, "vorname") == "Erika Maria"
    assert wert(seite, "nachname") == "Muster"


def test_gewaehlter_kunde_wird_nicht_verdoppelt(angemeldet, kunde):  # noqa: F811
    daten = {"kontakt_id": str(kunde.id), "empfaenger_name": kunde.briefname}
    leer = text(angemeldet.post(FENSTER, data=daten, headers=HTMX))
    assert wert(leer, "firmenname") == "" and wert(leer, "land") == "Deutschland"
    # Name überschrieben: Das ist jemand Neues
    daten["empfaenger_name"] = "Anders GmbH"
    assert wert(text(angemeldet.post(FENSTER, data=daten, headers=HTMX)), "firmenname") == (
        "Anders GmbH"
    )


def test_anlegen_liefert_die_auswahl(angemeldet, session, entwurf):  # noqa: F811
    seite = text(angemeldet.post(ANLEGEN, data=MUSTER, headers=HTMX))
    neu = session.query(Kontakt).filter_by(firmenname="Beispiel Bau GmbH").one()
    assert neu.ist_kunde and not neu.ist_lieferant and neu.kundennummer
    assert 'id="neuer-kunde"' in seite and "<form" not in seite
    assert f'<option value="{neu.id}"' in seite and 'data-strasse="Musterweg 5"' in seite

    # So schickt der Beleg ihn ab, danach ist der Entwurf mit dem Kunden verbunden
    angemeldet.post(
        f"/rechnungen/{entwurf.id}/bearbeiten",
        data={
            "kontakt_id": str(neu.id),
            "empfaenger_name": "Beispiel Bau GmbH",
            "rechnungsdatum": "2026-07-01",
            "leistung_art": "leistungsdatum",
            "leistung_von": "2026-07-01",
            "zahlungsziel_tage": "14",
            "titel": "Rechnung",
            "aktion": "speichern",
        },
    )
    session.expire_all()
    gespeichert = session.get(Rechnung, entwurf.id)
    assert gespeichert.kontakt_id == neu.id
    assert gespeichert.empfaenger_strasse == "Musterweg 5"


@pytest.mark.parametrize(
    ("daten", "fehler"),
    [
        ({"firmenname": ""}, "Firmenname fehlt."),
        ({"art": "person", "nachname": ""}, "Nachname fehlt."),
        ({"plz": "12"}, "Bitte fünfstellige Postleitzahl."),
    ],
)
def test_fehler_bleiben_im_fenster(angemeldet, session, daten, fehler):
    antwort = angemeldet.post(ANLEGEN, data={**MUSTER, **daten}, headers=HTMX)
    assert antwort.status_code == 200  # sonst setzt htmx die Antwort nicht ein
    assert fehler in text(antwort) and "Musterweg 5" in text(antwort)
    assert session.query(Kontakt).count() == 0


def test_steuerangaben_klappen_bei_fehlern_auf(angemeldet):
    seite = text(
        angemeldet.post(ANLEGEN, data={**MUSTER, "leitweg_id": "04011000-12345-00"}, headers=HTMX)
    )
    assert 'data-bereich="erechnung" open>' in seite


def test_doppelter_name_fragt_nach(angemeldet, session):
    angemeldet.post(ANLEGEN, data=MUSTER, headers=HTMX)
    vorhanden = session.query(Kontakt).one()
    seite = text(angemeldet.post(ANLEGEN, data=MUSTER, headers=HTMX))
    assert f'data-kunde-nehmen="{vorhanden.id}"' in seite and "Trotzdem anlegen" in seite
    assert session.query(Kontakt).count() == 1

    bestaetigt = wert(seite, "doppelt_ok")
    angemeldet.post(ANLEGEN, data={**MUSTER, "doppelt_ok": bestaetigt}, headers=HTMX)
    assert session.query(Kontakt).count() == 2


def test_bestaetigung_gilt_nur_fuer_diesen_namen(angemeldet, session):
    angemeldet.post(ANLEGEN, data=MUSTER, headers=HTMX)
    daten = {**MUSTER, "doppelt_ok": "Anderer Name GmbH"}
    assert "Trotzdem anlegen" in text(angemeldet.post(ANLEGEN, data=daten, headers=HTMX))
    assert session.query(Kontakt).count() == 1


def test_lieferant_mit_gleichem_namen_ist_nicht_waehlbar(angemeldet, admin):
    lege_kontakt_an({**MUSTER, "typ": "lieferant"}, admin.id)
    seite = text(angemeldet.post(ANLEGEN, data=MUSTER, headers=HTMX))
    assert "bisher nur Lieferant" in seite and "data-kunde-nehmen" not in seite


def test_nur_mit_recht(client, admin, session):
    neuer_nutzer(session, "lesen@example.org", "steuerberater")
    client.post("/anmelden", data={"email": "lesen@example.org", "passwort": ADMIN_PASSWORT})
    assert client.post(FENSTER, headers=HTMX).status_code == 403
    assert client.post(ANLEGEN, data=MUSTER, headers=HTMX).status_code == 403
    assert session.query(Kontakt).count() == 0
