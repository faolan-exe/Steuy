"""Skonto, Rechnung kopieren und eigene Kategorien."""

from datetime import date, timedelta

import pytest
from sqlalchemy import select, text

from app.domain.skonto import (
    SkontoUngueltig,
    prozent_text,
    pruefe_skonto,
    satz_fuer_rechnung,
    skontobetrag,
    xrechnung_zeile,
)
from app.models import Kategorie, Rechnung, Skonto
from app.services.rechnungen import finalisiere, kopiere_beleg, neuer_entwurf
from app.services.zahlungen import (
    buche_skonto,
    kennzahlen,
    skonto_moeglich,
    storniere_zahlung,
)
from tests.test_euer import ausgabe, kategorie_id, kz
from tests.test_rechnungen import auftritt, bank, kunde, pdf_text, speichern  # noqa: F401
from tests.test_zahlungen import rechnung, zahlen  # noqa: F401

HEUTE = date.today()

# ---------- Skonto: Regeln ----------


def test_skonto_rechnen_und_texte():
    assert skontobetrag(15220, 200) == 304  # 3,044 € → 3,04 €
    assert skontobetrag(10050, 250) == 251  # 2,5125 € → 2,51 €
    assert skontobetrag(0, 200) == 0 and skontobetrag(10000, 0) == 0
    assert prozent_text(200) == "2" and prozent_text(250) == "2,5" and prozent_text(275) == "2,75"
    satz = satz_fuer_rechnung(15220, 200, date(2026, 12, 4))
    assert "04.12.2026" in satz and "2 % Skonto (3,04 €)" in satz and "149,16 €" in satz
    assert xrechnung_zeile(7, 250) == "#SKONTO#TAGE=7#PROZENT=2.50#\n"


def test_skonto_pruefen():
    pruefe_skonto(0, None, 14)
    pruefe_skonto(200, 7, 14)
    with pytest.raises(SkontoUngueltig) as fehler:
        pruefe_skonto(200, 14, 14)
    assert fehler.value.feld == "skonto_tage" and "kürzer" in str(fehler.value)
    with pytest.raises(SkontoUngueltig):
        pruefe_skonto(200, None, 14)
    with pytest.raises(SkontoUngueltig):
        pruefe_skonto(0, 7, 14)
    with pytest.raises(SkontoUngueltig):
        pruefe_skonto(10000, 7, 14)


# ---------- Skonto: Rechnung ----------


@pytest.fixture
def mit_skonto(angemeldet, admin, kunde, bank, app):  # noqa: F811
    """152,20 €, 2 % Skonto bei Zahlung innerhalb von 7 Tagen, Zahlungsziel 14 Tage."""
    bank.email, bank.telefon = "info@example.com", "0221 123456"  # für die E-Rechnung
    entwurf = neuer_entwurf(admin.id)
    antwort = speichern(
        angemeldet,
        entwurf,
        kunde,
        rechnungsdatum=HEUTE.isoformat(),
        leistung_von=HEUTE.isoformat(),
        skonto_prozent="2",
        skonto_tage="7",
    )
    assert antwort.status_code == 302
    with app.app_context():
        return finalisiere(entwurf, admin.id)


def test_editor_speichert_und_prueft_skonto(angemeldet, admin, kunde, bank, session):  # noqa: F811
    entwurf = neuer_entwurf(admin.id)
    antwort = speichern(angemeldet, entwurf, kunde, skonto_prozent="2,5", skonto_tage="14")
    assert antwort.status_code == 422
    seite = antwort.get_data(as_text=True)
    assert "kürzer sein als das Zahlungsziel" in seite
    assert 'value="2,5"' in seite  # die Eingabe bleibt stehen
    assert speichern(angemeldet, entwurf, kunde, skonto_prozent="2,5", skonto_tage="7").status_code
    session.refresh(entwurf)
    assert (entwurf.skonto_bp, entwurf.skonto_tage) == (250, 7)
    seite = angemeldet.get(f"/rechnungen/{entwurf.id}/bearbeiten").get_data(as_text=True)
    assert 'value="2,5"' in seite
    speichern(angemeldet, entwurf, kunde, skonto_prozent="", skonto_tage="")
    session.refresh(entwurf)
    assert (entwurf.skonto_bp, entwurf.skonto_tage) == (0, None)


def test_skonto_steht_auf_pdf_und_in_der_erechnung(mit_skonto, angemeldet, session):
    from app.services import erechnung_erzeugen
    from app.services.einrichtung import aktuelles_gewerbe
    from app.services.rechnungen import absender_daten

    frist = HEUTE + timedelta(days=7)
    inhalt = angemeldet.get(f"/rechnungen/{mit_skonto.id}/pdf").data
    text_ = " ".join(pdf_text(inhalt).split())
    assert f"Bei Zahlung bis zum {frist:%d.%m.%Y} gewähren wir 2 % Skonto (3,04 €)" in text_
    xml = erechnung_erzeugen.erzeuge_xml(mit_skonto, absender_daten(aktuelles_gewerbe()))
    assert b"#SKONTO#TAGE=7#PROZENT=2.00#" in xml
    seite = angemeldet.get(f"/rechnungen/{mit_skonto.id}").get_data(as_text=True)
    assert "2 % (3,04 €)" in seite and f"bis {frist:%d.%m.%Y}" in seite


def test_xrechnung_mit_skonto_besteht_die_amtlichen_regeln(mit_skonto, session):
    from app.domain.erechnung_regeln import pruefe_regeln
    from app.services import erechnung_erzeugen
    from app.services.einrichtung import aktuelles_gewerbe
    from app.services.rechnungen import absender_daten

    daten = erechnung_erzeugen.daten(mit_skonto, absender_daten(aktuelles_gewerbe()))
    daten.kaeuferreferenz = "991-33333TEST-33"  # macht daraus eine XRechnung
    from app.domain.zugferd import baue_xml

    verstoesse = [m for m in pruefe_regeln(baue_xml(daten), True) if m.schwer]
    assert verstoesse == []


def test_zahlung_mit_skonto_schliesst_die_rechnung(mit_skonto, admin, session):
    assert mit_skonto.skonto_cent == 304
    zahlen(mit_skonto, admin, 15220 - 304, skonto=True)
    session.refresh(mit_skonto)
    assert mit_skonto.status == "bezahlt" and mit_skonto.offen_cent == 0
    assert mit_skonto.bezahlt_cent == 14916 and mit_skonto.skonto_abgezogen_cent == 304
    # In der EÜR und im Umsatz zählt nur das Geld, das wirklich angekommen ist
    assert kennzahlen(HEUTE.year)["einnahmen_cent"] == 14916
    from app.services.euer import berechne

    assert kz(berechne(HEUTE.year), "111")[0] == 14916


def test_skonto_nicht_hoeher_als_vereinbart(mit_skonto, admin, session):
    from app.domain.zahlung import ZahlungUngueltig

    with pytest.raises(ZahlungUngueltig, match="vereinbart sind aber nur 3,04 €"):
        zahlen(mit_skonto, admin, 14000, skonto=True)
    session.rollback()
    session.refresh(mit_skonto)
    assert mit_skonto.zahlungen == [] and mit_skonto.status == "offen"


def test_rest_nachtraeglich_als_skonto_ausbuchen(mit_skonto, angemeldet, admin, session):
    zahlen(mit_skonto, admin, 14916)
    session.refresh(mit_skonto)
    assert skonto_moeglich(mit_skonto) == 304
    seite = angemeldet.get(f"/rechnungen/{mit_skonto.id}").get_data(as_text=True)
    assert "Rest als Skonto ausbuchen" in seite
    antwort = angemeldet.post(f"/rechnungen/{mit_skonto.id}/skonto", follow_redirects=True)
    assert "3,04 € als Skonto ausgebucht" in antwort.get_data(as_text=True)
    session.refresh(mit_skonto)
    assert mit_skonto.status == "bezahlt" and skonto_moeglich(mit_skonto) == 0
    # Doppelklick: kein zweites Skonto
    angemeldet.post(f"/rechnungen/{mit_skonto.id}/skonto")
    assert session.execute(select(Skonto)).scalars().all().__len__() == 1


def test_skonto_geht_mit_der_zahlung_zurueck(mit_skonto, admin, session):
    zahlung = zahlen(mit_skonto, admin, 14916, skonto=True)
    storniere_zahlung(zahlung, admin.id)
    session.refresh(mit_skonto)
    assert mit_skonto.status == "offen" and mit_skonto.offen_cent == 15220
    assert mit_skonto.skonto_abgezogen_cent == 0
    # Danach lässt sich neu zahlen, auch wieder mit Skonto
    zahlen(mit_skonto, admin, 14916, skonto=True)
    session.refresh(mit_skonto)
    assert mit_skonto.status == "bezahlt"


def test_skonto_ist_unveraenderlich(mit_skonto, admin, session):
    zahlen(mit_skonto, admin, 14916, skonto=True)
    with pytest.raises(Exception, match="unveränderlich"):
        session.execute(text("UPDATE skonto SET betrag_cent = 1"))
    session.rollback()


def test_ohne_vereinbarung_nur_kleine_reste_anbieten(rechnung, admin, session):  # noqa: F811
    zahlen(rechnung, admin, 15000)  # 2,20 € weniger, unter 5 %
    session.refresh(rechnung)
    assert skonto_moeglich(rechnung) == 220
    buche_skonto(rechnung, admin.id)
    session.refresh(rechnung)
    assert rechnung.status == "bezahlt"


def test_teilzahlung_wird_nicht_als_skonto_angeboten(rechnung, admin, session):  # noqa: F811
    from app.domain.zahlung import ZahlungUngueltig

    with pytest.raises(ZahlungUngueltig, match="höchstens 5 %"):
        zahlen(rechnung, admin, 7000, skonto=True)
    session.rollback()
    zahlen(rechnung, admin, 7000)
    session.refresh(rechnung)
    assert skonto_moeglich(rechnung) == 0
    with pytest.raises(ZahlungUngueltig, match="höchstens 5 %"):
        buche_skonto(rechnung, admin.id)


def test_skonto_aus_angebot_in_rechnung(angemeldet, admin, kunde, bank, session, app):  # noqa: F811
    from app.services.rechnungen import rechnung_aus_angebot

    angebot = neuer_entwurf(admin.id, "angebot")
    speichern(
        angemeldet, angebot, kunde, zahlungsziel_tage="30", skonto_prozent="3", skonto_tage="10"
    )
    with app.app_context():
        angebot = finalisiere(angebot, admin.id)
    neu = rechnung_aus_angebot(angebot, admin.id)
    assert (neu.zahlungsziel_tage, neu.skonto_bp, neu.skonto_tage) == (30, 300, 10)


# ---------- Rechnung kopieren ----------


def test_rechnung_kopieren(rechnung, angemeldet, admin, kunde, session):  # noqa: F811
    zahlen(rechnung, admin, 15220)
    kunde.strasse = "Neumarkt 1"
    session.commit()
    seite = angemeldet.get(f"/rechnungen/{rechnung.id}").get_data(as_text=True)
    assert ">Kopieren</button>" in seite
    antwort = angemeldet.post(f"/rechnungen/{rechnung.id}/kopieren")
    assert antwort.status_code == 302
    kopie = session.execute(select(Rechnung).where(Rechnung.status == "entwurf")).scalar_one()
    assert antwort.headers["Location"].endswith(f"/rechnungen/{kopie.id}/bearbeiten")
    assert kopie.nummer is None and kopie.belegart == "rechnung" and kopie.bezug_id is None
    assert kopie.rechnungsdatum == HEUTE and kopie.zahlungen == []
    assert kopie.summe_cent == rechnung.summe_cent
    assert [p.bezeichnung for p in kopie.positionen] == [p.bezeichnung for p in rechnung.positionen]
    assert kopie.kontakt_id == kunde.id
    assert kopie.empfaenger_strasse == "Neumarkt 1"  # frisch aus dem Kontakt
    assert kopie.hinweis_steuerbefreiung == rechnung.hinweis_steuerbefreiung
    # Die alte Rechnung bleibt, wie sie war
    session.refresh(rechnung)
    assert rechnung.status == "bezahlt" and rechnung.empfaenger_strasse == "Markt 5"


def test_angebot_kopieren_bleibt_angebot(angemeldet, admin, kunde, bank, session, app):  # noqa: F811
    angebot = neuer_entwurf(admin.id, "angebot")
    speichern(angemeldet, angebot, kunde)
    kopie = kopiere_beleg(angebot, admin.id)
    assert kopie.belegart == "angebot" and kopie.titel == angebot.titel


def test_korrektur_laesst_sich_nicht_kopieren(rechnung, angemeldet, admin, session, app):  # noqa: F811
    from app.services.rechnungen import storniere_rechnung

    with app.app_context():
        korrektur = storniere_rechnung(rechnung, admin.id)
    seite = angemeldet.get(f"/rechnungen/{korrektur.id}").get_data(as_text=True)
    assert ">Kopieren</button>" not in seite
    antwort = angemeldet.post(f"/rechnungen/{korrektur.id}/kopieren", follow_redirects=True)
    assert "nur Rechnungen und Angebote" in antwort.get_data(as_text=True)


# ---------- Eigene Kategorien ----------


def test_eigene_kategorie_anlegen_und_in_der_euer(angemeldet, admin, session):
    seite = angemeldet.get("/einstellungen/kategorien").get_data(as_text=True)
    assert "Eigene Kategorien" in seite and "Büromaterial" in seite
    material = kategorie_id(session, "Waren und Material")
    antwort = angemeldet.post(
        "/einstellungen/kategorien",
        data={"name": "Objektive", "vorbild_id": str(material)},
        follow_redirects=True,
    )
    assert "Kategorie „Objektive“ angelegt" in antwort.get_data(as_text=True)
    objektive = session.execute(select(Kategorie).where(Kategorie.name == "Objektive")).scalar_one()
    assert objektive.art == "ausgabe" and objektive.vorbild_id == material

    # Steht beim Buchen zur Auswahl und landet in der Zeile des Vorbilds (Kz 100)
    assert "Objektive" in angemeldet.get("/buchungen/neu").get_data(as_text=True)
    ausgabe(session, admin, "Objektive", 50000)
    ausgabe(session, admin, "Waren und Material", 1000)
    from app.services.euer import berechne

    betrag, posten = kz(berechne(HEUTE.year), "100")
    assert betrag == 51000 and len(posten) == 2


def test_eigene_kategorie_regeln(angemeldet, admin, session):
    from app.services.kategorien import (
        KategorieUngueltig,
        aendere,
        lege_an,
        loesche,
        setze_aktiv,
    )

    buero = session.get(Kategorie, kategorie_id(session, "Büromaterial"))
    with pytest.raises(KategorieUngueltig, match="gibt es schon"):
        lege_an("büromaterial", buero.id, None, admin.id)
    with pytest.raises(KategorieUngueltig) as fehler:
        lege_an("Papier", None, None, admin.id)
    assert fehler.value.feld == "vorbild_id"
    with pytest.raises(KategorieUngueltig, match="Mitgelieferte"):
        setze_aktiv(buero, False, admin.id)

    papier = lege_an("  Papier  und Toner ", buero.id, None, admin.id)
    assert papier.name == "Papier und Toner"
    # Gegenseitig keine eigene Kategorie als Vorbild
    with pytest.raises(KategorieUngueltig):
        lege_an("Druckerpapier", papier.id, None, admin.id)

    ausgabe(session, admin, "Papier und Toner", 990)
    software = kategorie_id(session, "Software und Abos")
    with pytest.raises(KategorieUngueltig, match="schon gebucht"):
        aendere(papier, "Papier und Toner", software, None, admin.id)
    session.rollback()
    assert aendere(papier, "Papier & Toner", buero.id, None, admin.id)
    with pytest.raises(KategorieUngueltig, match="nur noch ausblenden"):
        loesche(papier, admin.id)

    setze_aktiv(papier, False, admin.id)
    from app.services.buchungen import kategorien

    assert papier not in kategorien("ausgabe")

    leer = lege_an("Noch nie gebucht", buero.id, None, admin.id)
    loesche(leer, admin.id)
    assert (
        session.execute(select(Kategorie).where(Kategorie.name == "Noch nie gebucht")).first()
        is None
    )


def test_eigene_kategorie_fragt_nach_abschreibung_wie_ihr_vorbild(admin, session):
    from app.services.anlagen import ueber_gwg_grenze
    from app.services.kategorien import lege_an

    gwg = kategorie_id(session, "Geringwertige Anschaffungen")
    lege_an("Kameras", gwg, None, admin.id)
    buchung = ausgabe(session, admin, "Kameras", 120000)
    assert ueber_gwg_grenze(buchung)


def test_eigene_kategorie_im_datev_export(admin, session):
    from app.domain.datev import konto
    from app.services.export import _datev_posten
    from app.services.kategorien import lege_an

    werbung = kategorie_id(session, "Werbung")
    lege_an("Flyer", werbung, None, admin.id)
    buchung = ausgabe(session, admin, "Flyer", 5000)
    posten = _datev_posten(buchung.zahlungen[0])
    assert posten.kategorie == "Werbung"
    assert konto(posten.kategorie, "ausgabe", "SKR03") == konto("Werbung", "ausgabe", "SKR03")


def test_kategorien_nur_mit_recht(client, session):
    from tests.conftest import ADMIN_PASSWORT, neuer_nutzer

    neuer_nutzer(session, "lesen@example.com", "mitarbeiter")
    client.post("/anmelden", data={"email": "lesen@example.com", "passwort": ADMIN_PASSWORT})
    assert client.get("/einstellungen/kategorien").status_code in (302, 403)
