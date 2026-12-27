import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.models import Gewerbe, Nutzer, Protokoll
from app.services.einrichtung import BereitsEingerichtet, richte_ein
from tests.conftest import ADMIN_EMAIL, ADMIN_PASSWORT, FIRMENDATEN


def formular(**ueberschreiben):
    daten = {
        **FIRMENDATEN,
        "einzelunternehmen": "y",
        "umsatz_passt": "y",
        "admin_name": "Erika Mustermann",
        "admin_email": ADMIN_EMAIL,
        "passwort": ADMIN_PASSWORT,
        "passwort_wiederholen": ADMIN_PASSWORT,
    }
    daten.update(ueberschreiben)
    return {k: v for k, v in daten.items() if v is not None}


@pytest.mark.parametrize("pfad", ["/", "/anmelden", "/einstellungen/firma"])
def test_ohne_einrichtung_fuehrt_alles_zur_einrichtung(client, pfad):
    antwort = client.get(pfad)
    assert antwort.status_code == 302
    assert antwort.headers["Location"].endswith("/einrichtung")


def test_einrichtungsseite_zeigt_grenzwerte(client):
    seite = client.get("/einrichtung").get_data(as_text=True)
    assert "25.000,00 €" in seite
    assert "100.000,00 €" in seite


def test_einrichtung_legt_gewerbe_admin_und_protokoll_an(client, session):
    antwort = client.post("/einrichtung", data=formular())
    assert antwort.status_code == 302
    assert antwort.headers["Location"].endswith("/rundgang")

    gewerbe = session.get(Gewerbe, 1)
    assert gewerbe.name == "Musterwerkstatt"
    assert gewerbe.telefon is None  # leere Felder werden NULL

    admin = session.execute(select(Nutzer)).scalar_one()
    assert admin.rolle == "admin"
    assert admin.passwort_hash != ADMIN_PASSWORT

    aktionen = session.execute(select(Protokoll.aktion)).scalars().all()
    assert "einrichtung" in aktionen

    # direkt angemeldet
    assert client.get("/").status_code == 200


def test_email_wird_normalisiert(client, session):
    client.post("/einrichtung", data=formular(admin_email="  Erika@Musterwerkstatt.EXAMPLE "))
    assert session.execute(select(Nutzer.email)).scalar_one() == ADMIN_EMAIL


@pytest.mark.parametrize("feld", ["einzelunternehmen", "umsatz_passt"])
def test_ohne_kleinunternehmer_voraussetzung_keine_einrichtung(client, session, feld):
    antwort = client.post("/einrichtung", data=formular(**{feld: None}))
    assert antwort.status_code == 200
    assert "nur für Kleinunternehmer" in antwort.get_data(as_text=True)
    assert session.get(Gewerbe, 1) is None


@pytest.mark.parametrize(
    ("aenderung", "meldung"),
    [
        ({"passwort": "kurz", "passwort_wiederholen": "kurz"}, "mindestens 10 Zeichen"),
        ({"passwort_wiederholen": "etwas-anderes-123"}, "stimmen nicht überein"),
        ({"admin_email": "keine-email"}, "gültige E-Mail-Adresse"),
        ({"plz": "1234"}, "fünfstellige Postleitzahl"),
        ({"name": ""}, "Pflichtfeld"),
    ],
)
def test_einrichtung_prueft_eingaben(client, session, aenderung, meldung):
    antwort = client.post("/einrichtung", data=formular(**aenderung))
    assert antwort.status_code == 200
    assert meldung in antwort.get_data(as_text=True)
    assert session.get(Gewerbe, 1) is None


def test_einrichtung_nur_einmal(client, admin):
    assert client.get("/einrichtung").status_code == 404
    assert (
        client.post("/einrichtung", data=formular(admin_email="neu@x.example")).status_code == 404
    )


def test_service_verhindert_zweite_einrichtung(admin):
    with pytest.raises(BereitsEingerichtet):
        richte_ein(dict(FIRMENDATEN), "Zweiter", "zweiter@x.example", ADMIN_PASSWORT)


def test_datenbank_erlaubt_nur_ein_gewerbe(admin, session):
    with pytest.raises(IntegrityError), session.begin_nested():
        session.execute(
            text(
                "INSERT INTO gewerbe (id, name, inhaber, strasse, plz, ort, email) "
                "VALUES (2, 'x', 'x', 'x', '12345', 'x', 'x@x.example')"
            )
        )


# ---------- Einrichtung nur aus dem eigenen Netz ----------

AUSSEN = {"REMOTE_ADDR": "203.0.113.50"}
HTTPS = "https://steuy.example"


def test_einrichtung_von_aussen_ist_gesperrt(client, session):
    """Wer zuerst einrichtet, wird Admin: Aus dem Internet darf das nicht jeder sein."""
    antwort = client.get("/einrichtung", environ_base=AUSSEN, base_url=HTTPS)
    assert antwort.status_code == 403
    seite = antwort.get_data(as_text=True)
    assert "nur aus dem eigenen Netz" in seite and "admin_email" not in seite
    antwort = client.post("/einrichtung", data=formular(), environ_base=AUSSEN, base_url=HTTPS)
    assert antwort.status_code == 403
    assert session.execute(select(Nutzer)).first() is None
    assert session.execute(select(Gewerbe)).first() is None


def test_einrichtung_aus_dem_eigenen_netz_geht_weiter(client, session):
    for adresse in ("192.168.178.20", "10.0.0.5", "127.0.0.1"):
        antwort = client.get("/einrichtung", environ_base={"REMOTE_ADDR": adresse})
        assert antwort.status_code == 200 and "admin_email" in antwort.get_data(as_text=True)


def test_einrichtung_hinter_unbekanntem_proxy_gilt_als_aussen(client):
    """Ohne PROXY_ANZAHL ist die Adresse die des Proxys. Meldet er einen Besucher, weiß steuy
    nicht, wer wirklich fragt, und lässt die Einrichtung nicht zu."""
    antwort = client.get(
        "/einrichtung",
        environ_base={"REMOTE_ADDR": "172.18.0.1"},
        headers={"X-Forwarded-For": "203.0.113.50"},
    )
    assert antwort.status_code == 403


def test_einrichtung_von_aussen_mit_code(app, client, session):
    app.config["EINRICHTUNGS_CODE"] = "mein-einmaliger-code-4711"
    try:
        seite = client.get("/einrichtung", environ_base=AUSSEN, base_url=HTTPS)
        assert seite.status_code == 403 and "Einrichtungscode" in seite.get_data(as_text=True)
        falsch = client.post(
            "/einrichtung",
            data={"einrichtungscode": "geraten"},
            environ_base=AUSSEN,
            base_url=HTTPS,
        )
        assert falsch.status_code == 403 and "stimmt nicht" in falsch.get_data(as_text=True)
        richtig = client.post(
            "/einrichtung",
            data={"einrichtungscode": " mein-einmaliger-code-4711 "},
            environ_base=AUSSEN,
            base_url=HTTPS,
        )
        assert richtig.status_code == 302
        offen = client.get("/einrichtung", environ_base=AUSSEN, base_url=HTTPS)
        assert offen.status_code == 200 and "admin_email" in offen.get_data(as_text=True)
        fertig = client.post("/einrichtung", data=formular(), environ_base=AUSSEN, base_url=HTTPS)
        assert fertig.status_code == 302
        assert session.execute(select(Nutzer)).scalar_one().email == ADMIN_EMAIL
    finally:
        app.config["EINRICHTUNGS_CODE"] = ""


def test_einrichtungscode_laesst_sich_nicht_durchprobieren(app, client):
    app.config["EINRICHTUNGS_CODE"] = "mein-einmaliger-code-4711"
    try:
        for i in range(10):
            client.post(
                "/einrichtung",
                data={"einrichtungscode": f"versuch{i}"},
                environ_base={"REMOTE_ADDR": f"203.0.113.{i + 1}"},
                base_url=HTTPS,
            )
        gesperrt = client.post(
            "/einrichtung",
            data={"einrichtungscode": "mein-einmaliger-code-4711"},
            environ_base=AUSSEN,
            base_url=HTTPS,
        )
        assert gesperrt.status_code == 403 and "Zu viele" in gesperrt.get_data(as_text=True)
    finally:
        app.config["EINRICHTUNGS_CODE"] = ""


def test_ohne_gesetzten_code_hilft_kein_geratener(client, session):
    antwort = client.post(
        "/einrichtung", data={"einrichtungscode": ""}, environ_base=AUSSEN, base_url=HTTPS
    )
    assert antwort.status_code == 403 and "EINRICHTUNGS_CODE" in antwort.get_data(as_text=True)
