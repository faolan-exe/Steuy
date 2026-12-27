"""Vorschau-Spalte neben den Listen für Angebote, Rechnungen und Belege."""

import io
from datetime import date

import pytest
from PIL import Image

from app.models import Beleg
from app.services import vorschaubild
from app.services.artikel import lege_artikel_an
from app.services.buchungen import Buchungsdaten, lege_entwurf_an
from app.services.kontakte import lege_kontakt_an
from app.services.texterkennung import EINZELN
from tests.conftest import ADMIN_PASSWORT, neuer_nutzer
from tests.test_angebote import angebot  # noqa: F401
from tests.test_rechnungen import bank, entwurf, kunde  # noqa: F401
from tests.test_zahlungen import rechnung  # noqa: F401

HTMX = {"HX-Request": "true"}


def lade_beleg(client, session, name: str, inhalt: bytes) -> Beleg:
    client.post("/belege/hochladen", data={"dateien": (io.BytesIO(inhalt), name)})
    return session.query(Beleg).order_by(Beleg.id.desc()).first()


def png() -> bytes:
    ausgabe = io.BytesIO()
    Image.new("RGB", (40, 60), "white").save(ausgabe, "PNG")
    return ausgabe.getvalue()


def pdf(breite=595, hoehe=842) -> bytes:
    ausgabe = io.BytesIO()
    from pypdf import PdfWriter

    schreiber = PdfWriter()
    schreiber.add_blank_page(breite, hoehe)
    schreiber.write(ausgabe)
    return ausgabe.getvalue()


# ---------- Listen ----------


def test_listen_haben_filter_liste_und_vorschau(angemeldet, rechnung):  # noqa: F811
    for pfad in ("/rechnungen", "/angebote", "/belege?filter=alle"):
        seite = angemeldet.get(pfad).get_data(as_text=True)
        assert 'class="listenhaupt"' in seite and 'id="vorschau-spalte"' in seite
        assert seite.count("<div") == seite.count("</div>")
    liste = angemeldet.get("/rechnungen").get_data(as_text=True)
    assert f'data-vorschau="/rechnungen/{rechnung.id}/vorschau-spalte"' in liste
    # Ohne JavaScript und auf schmalen Bildschirmen öffnet der Link die Seite
    assert f'class="zeilenlink" href="/rechnungen/{rechnung.id}"' in liste


# ---------- Rechnungen und Angebote ----------


def test_vorschau_einer_rechnung(angemeldet, rechnung):  # noqa: F811
    antwort = angemeldet.get(f"/rechnungen/{rechnung.id}/vorschau-spalte", headers=HTMX)
    text = antwort.get_data(as_text=True)
    assert antwort.status_code == 200 and "<html" not in text
    assert rechnung.nummer in text and "Zahlung erfassen" in text and "Senden" in text
    assert f'src="/rechnungen/{rechnung.id}/bild"' in text


def test_vorschau_eines_entwurfs_fuehrt_zum_bearbeiten(angemeldet, entwurf):  # noqa: F811
    text = angemeldet.get(f"/rechnungen/{entwurf.id}/vorschau-spalte", headers=HTMX).text
    assert "Bearbeiten" in text and "Zahlung erfassen" not in text and "Senden" not in text


def test_vorschau_eines_angebots(angemeldet, angebot):  # noqa: F811
    text = angemeldet.get(f"/rechnungen/{angebot.id}/vorschau-spalte", headers=HTMX).text
    assert "Gültig bis" in text and "Zahlung erfassen" not in text


def test_direkt_aufgerufen_geht_es_zur_seite(angemeldet, rechnung):  # noqa: F811
    antwort = angemeldet.get(f"/rechnungen/{rechnung.id}/vorschau-spalte")
    assert antwort.headers["Location"].endswith(f"/rechnungen/{rechnung.id}")


def test_bild_der_rechnung(angemeldet, rechnung):  # noqa: F811
    antwort = angemeldet.get(f"/rechnungen/{rechnung.id}/bild")
    assert antwort.mimetype == "image/png" and antwort.headers["Cache-Control"] == "no-store"
    bild = Image.open(io.BytesIO(antwort.data))
    assert 990 <= bild.width <= 1001 and bild.height > bild.width


# ---------- Belege und Buchungen ----------


def test_vorschau_eines_neuen_belegs(angemeldet, session):
    beleg = lade_beleg(angemeldet, session, "tankquittung.pdf", pdf())
    text = angemeldet.get(f"/belege/{beleg.id}/vorschau-spalte", headers=HTMX).text
    assert "tankquittung.pdf" in text and "Prüfen und buchen" in text
    assert f'src="/belege/{beleg.id}/bild"' in text
    assert angemeldet.get(f"/belege/{beleg.id}/bild").mimetype == "image/png"


def test_foto_kommt_direkt_aus_der_ablage(angemeldet, session):
    beleg = lade_beleg(angemeldet, session, "bon.png", png())
    text = angemeldet.get(f"/belege/{beleg.id}/vorschau-spalte", headers=HTMX).text
    assert f'src="/belege/{beleg.id}/datei"' in text
    assert angemeldet.get(f"/belege/{beleg.id}/bild").status_code == 404


def test_vorschau_einer_buchung_ohne_datei(angemeldet, admin, session):
    buchung = lege_entwurf_an(
        Buchungsdaten(
            art="ausgabe",
            belegdatum=date(2026, 10, 1),
            betrag_cent=1999,
            kategorie_id=None,
            partner="<b>Muster</b> GmbH",
        ),
        admin.id,
    )
    text = angemeldet.get(f"/buchungen/{buchung.id}/vorschau-spalte", headers=HTMX).text
    assert "19,99 €" in text and "keine Datei" in text
    assert "&lt;b&gt;Muster" in text and "<b>Muster" not in text


def test_ohne_anmeldung_keine_vorschau(client, admin):
    for pfad in ("rechnungen/1/vorschau-spalte", "rechnungen/1/bild", "belege/1/bild"):
        assert client.get(f"/{pfad}").status_code == 302


# ---------- Bild ----------


@pytest.mark.parametrize("groesse", [(595, 842), (100000, 100000), (10, 14000), (14000, 10)])
def test_bild_bleibt_klein(app, groesse):
    with app.app_context():
        inhalt = vorschaubild.erste_seite(pdf(*groesse))
    bild = Image.open(io.BytesIO(inhalt))
    assert bild.width <= vorschaubild.BREITE + 1 and bild.height <= vorschaubild.MAX_HOEHE + 1


def test_kaputte_datei_und_belegte_bibliothek(app, monkeypatch):
    monkeypatch.setattr(vorschaubild, "WARTEZEIT", 0.01)
    with app.app_context():
        assert vorschaubild.erste_seite(b"%PDF-1.7 kaputt") is None
        with EINZELN:
            assert vorschaubild.erste_seite(pdf()) is None
        assert vorschaubild.erste_seite(pdf()) is not None


# ---------- Kontakte: Übersicht und Grunddaten ----------


def schnell(client, art, objekt, **daten):
    return client.post(f"/{art}/{objekt.id}/schnell", data=daten, headers=HTMX)


def test_kontakt_uebersicht(angemeldet, rechnung, kunde):  # noqa: F811
    text = angemeldet.get(f"/kontakte/{kunde.id}/vorschau-spalte", headers=HTMX).text
    assert "Café Sonnenschein" in text and "Neue Rechnung" in text and rechnung.nummer in text
    assert "Noch offen" in text and "Grunddaten ändern" in text
    liste = angemeldet.get("/kontakte").text
    assert f'data-vorschau="/kontakte/{kunde.id}/vorschau-spalte"' in liste
    assert 'id="vorschau-spalte"' in liste and liste.count("<div") == liste.count("</div>")


def test_kontakt_schnell_aendern_laesst_den_rest_in_ruhe(angemeldet, admin, session):
    kontakt = lege_kontakt_an(
        {
            "art": "firma",
            "firmenname": "Muster GmbH",
            "typ": "beides",
            "adresszusatz": "Hinterhaus",
            "plz": "50667",
            "ort": "Köln",
            "land": "Deutschland",
            "ust_idnr": "DE123456789",
            "mahnsperre": True,
        },
        admin.id,
    )
    nummern = (kontakt.kundennummer, kontakt.lieferantennummer)
    antwort = schnell(
        angemeldet,
        "kontakte",
        kontakt,
        firmenname="Muster AG",
        strasse="Neue Straße 1",
        plz="50668",
        ort="Köln",
        email="Post@Muster.example",
        # nicht im Schnellformular, darf also nichts bewirken
        ust_idnr="",
        typ="kunde",
        land="Schweiz",
    )
    assert "Gespeichert." in antwort.text and antwort.headers["HX-Trigger"] == "liste-neu"
    session.refresh(kontakt)
    assert (kontakt.firmenname, kontakt.strasse, kontakt.plz) == (
        "Muster AG",
        "Neue Straße 1",
        "50668",
    )
    assert kontakt.email == "post@muster.example"
    assert (kontakt.adresszusatz, kontakt.ust_idnr) == ("Hinterhaus", "DE123456789")
    assert kontakt.land == "Deutschland" and kontakt.mahnsperre
    assert kontakt.ist_kunde and kontakt.ist_lieferant
    assert (kontakt.kundennummer, kontakt.lieferantennummer) == nummern


def test_kontakt_schnell_aendern_prueft(angemeldet, session, kunde):  # noqa: F811
    antwort = schnell(angemeldet, "kontakte", kunde, firmenname=" ", plz="12", email="kein")
    assert antwort.status_code == 200 and "HX-Trigger" not in antwort.headers
    for meldung in ("Firmenname fehlt.", "fünfstellige Postleitzahl"):
        assert meldung in antwort.text
    assert '<details class="schnellformular" open>' in antwort.text
    session.refresh(kunde)
    assert kunde.firmenname == "Café Sonnenschein"


def test_person_schnell_aendern(angemeldet, admin, session):
    person = lege_kontakt_an(
        {"art": "person", "anrede": "Frau", "nachname": "Weber", "typ": "kunde"}, admin.id
    )
    schnell(angemeldet, "kontakte", person, vorname="Jona", nachname="Weber")
    session.refresh(person)
    assert (person.anrede, person.vorname, person.art) == ("Frau", "Jona", "person")


# ---------- Artikel ----------


@pytest.fixture
def artikel(admin):
    return lege_artikel_an(
        {
            "typ": "service",
            "bezeichnung": "Auftritt",
            "artikelnummer": "A-1",
            "einheit": "Stunde",
            "preis_cent": 6500,
            "notiz": "intern",
        },
        admin.id,
    )


def test_artikel_uebersicht_und_schnell_aendern(angemeldet, session, artikel):
    text = angemeldet.get(f"/artikel/{artikel.id}/vorschau-spalte", headers=HTMX).text
    assert "65,00 €" in text and "noch nie" in text and "intern" in text
    antwort = schnell(
        angemeldet,
        "artikel",
        artikel,
        bezeichnung="Auftritt mit Technik",
        preis="80,50",
        einheit="Stunde",
        beschreibung="Musik",
        artikelnummer="X",
    )
    assert "Gespeichert." in antwort.text and antwort.headers["HX-Trigger"] == "liste-neu"
    session.refresh(artikel)
    assert (artikel.bezeichnung, artikel.preis_cent) == ("Auftritt mit Technik", 8050)
    assert (artikel.artikelnummer, artikel.typ, artikel.notiz) == ("A-1", "service", "intern")


def test_artikel_schnell_aendern_prueft(angemeldet, session, artikel):
    antwort = schnell(angemeldet, "artikel", artikel, bezeichnung="", preis="abc", einheit="Stunde")
    assert "Pflichtfeld" in antwort.text and "Ungültiger Betrag" in antwort.text
    session.refresh(artikel)
    assert artikel.preis_cent == 6500


def test_nur_mit_recht_aendern(angemeldet, client, session, artikel, kunde):  # noqa: F811
    neuer_nutzer(session, "lesen@example.org", "steuerberater")
    angemeldet.post("/abmelden")
    client.post("/anmelden", data={"email": "lesen@example.org", "passwort": ADMIN_PASSWORT})
    for art, objekt in (("artikel", artikel), ("kontakte", kunde)):
        antwort = client.get(f"/{art}/{objekt.id}/vorschau-spalte", headers=HTMX)
        assert antwort.status_code == 200 and "Speichern" not in antwort.text
        assert schnell(client, art, objekt, bezeichnung="X", firmenname="X").status_code == 403
