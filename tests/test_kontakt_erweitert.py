"""Kontakte mit Ansprechpartnern, weiteren Adressen, Konditionen, Bankkonto und Tags, und was
davon in Belegen, Mails und Exporten ankommt. Alle Namen sind erfunden."""

import re
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.domain.erechnung_regeln import pruefe_regeln
from app.domain.gln import GlnFehler, pruefe_gln
from app.domain.zugferd import Partei, baue_xml, pruefe
from app.models import Kontakt, Protokoll, Rechnung
from app.services.export import TABELLEN
from app.services.kontakte import aendere_grunddaten, lege_kontakt_an, suche_kontakte
from app.services.rechnungen import neuer_entwurf
from app.services.suche import suche
from tests.test_email import ausgang, mail_eingerichtet  # noqa: F401
from tests.test_lieferschein import pdf_text
from tests.test_rechnungen import auftritt, bank, kunde  # noqa: F401
from tests.test_wechsel_export import herunterladen
from tests.test_zahlungen import rechnung  # noqa: F401
from tests.test_zugferd import baum, stoff, wert

IBAN = "DE89370400440532013000"
FIRMA = {
    "art": "firma",
    "typ": "beides",
    "firmenname": "Beispiel Bau GmbH",
    "strasse": "Musterweg 5",
    "plz": "12345",
    "ort": "Musterstadt",
    "land": "Deutschland",
    "email": "info@beispielbau.example",
}
VOLL = {
    **FIRMA,
    "kundennummer": "20500",
    "lieferantennummer": "80001",
    "kundennummer_extern": "K-77",
    "ansprechpartner-0-anrede": "Frau",
    "ansprechpartner-0-vorname": "Erika",
    "ansprechpartner-0-nachname": "Muster",
    "ansprechpartner-0-auf_beleg": "y",
    "ansprechpartner-0-email": "Erika@Beispielbau.example",
    # Lücke nach dem Entfernen einer Zeile
    "ansprechpartner-3-funktion": "Buchhaltung",
    "ansprechpartner-3-email": "rechnung@beispielbau.example",
    "ansprechpartner-3-belege_per_mail": "y",
    "ansprechpartner-4-vorname": " ",
    "kontaktwege-0-art": "web",
    "kontaktwege-0-wert": "www.beispielbau.example",
    "kontaktwege-1-art": "email",
    "kontaktwege-1-wert": "zentrale@beispielbau.example",
    "kontaktwege-1-bezeichnung": "Zentrale",
    "liefer_strasse": "Baustelle 1",
    "liefer_plz": "54321",
    "liefer_ort": "Lagerort",
    "rabatt": "12,5",
    "zahlungsziel_tage": "30",
    "skonto_prozent": "2",
    "skonto_tage": "10",
    "lieferbedingung": "frei Haus",
    "kontoinhaber": "Beispiel Bau",
    "iban": "de89 3704 0044 0532 0130 00",
    "bic": "cobadeffxxx",
    "gln": "4012345000009",
    "tag_liste": "Stammkunde, Bau,  stammkunde ,",
}


def text(antwort) -> str:
    return antwort.get_data(as_text=True)


@pytest.fixture
def firma(angemeldet, session, bank):  # noqa: F811
    antwort = angemeldet.post("/kontakte/neu", data=VOLL)
    assert antwort.status_code == 302, re.findall(r'feldfehler"[^>]*>([^<]+)', text(antwort))
    return session.execute(select(Kontakt)).scalar_one()


def test_gln():
    assert pruefe_gln("4012345 00000 9") == "4012345000009"
    for falsch in ("4012345000008", "401234500000", "abc", ""):
        with pytest.raises(GlnFehler):
            pruefe_gln(falsch)


def test_alles_wird_gespeichert(firma):
    assert (firma.kundennummer, firma.lieferantennummer) == (20500, 80001)
    assert [a.name for a in firma.ansprechpartner] == ["Frau Erika Muster", "Buchhaltung"]
    assert firma.ansprechpartner[0].email == "erika@beispielbau.example"
    assert firma.kontaktwege[0].wert == "https://www.beispielbau.example"
    assert (firma.rabatt_bp, firma.zahlungsziel_tage) == (1250, 30)
    assert (firma.skonto_bp, firma.skonto_tage) == (200, 10)
    assert (firma.iban, firma.bic) == (IBAN, "COBADEFFXXX")
    assert firma.tags == ["Stammkunde", "Bau"]
    assert firma.liefer_land == "Deutschland"


def test_anzeige_auf_seite_und_in_der_spalte(angemeldet, firma):
    seite = text(angemeldet.get(f"/kontakte/{firma.id}"))
    for erwartet in (
        "Frau Erika Muster",
        "bekommt Belege",
        "https://www.beispielbau.example",
        "Baustelle 1",
        "12,5 % Rabatt · 30 Tage Zahlungsziel",
        "DE89 3704 0044 0532 0130 00",
        "4012345000009",
        "K-77",
    ):
        assert erwartet in seite, erwartet
    assert "Frau Erika Muster" in text(
        angemeldet.get(f"/kontakte/{firma.id}/vorschau-spalte", headers={"HX-Request": "true"})
    )


def test_bearbeiten_zeigt_werte_und_speichert_unveraendert(angemeldet, firma, session):
    seite = text(angemeldet.get(f"/kontakte/{firma.id}/bearbeiten"))
    assert 'value="12,5"' in seite and 'value="Stammkunde, Bau"' in seite
    assert 'data-bereich="ansprechpartner" open' in seite
    # Ohne Inhalt bleibt ein Bereich zugeklappt
    assert 'data-bereich="notiz" open' not in seite
    vorher = session.query(Protokoll).count()
    angemeldet.post(f"/kontakte/{firma.id}/bearbeiten", data=VOLL)
    assert session.query(Protokoll).count() == vorher


def test_ansprechpartner_entfernen(angemeldet, firma, session):
    ohne = {k: v for k, v in VOLL.items() if not k.startswith("ansprechpartner-0")}
    angemeldet.post(f"/kontakte/{firma.id}/bearbeiten", data=ohne)
    session.expire_all()
    assert [a.name for a in session.get(Kontakt, firma.id).ansprechpartner] == ["Buchhaltung"]


def test_grunddaten_in_der_spalte_lassen_den_rest_stehen(firma, admin, session):
    aendere_grunddaten(firma, {"telefon": "0123 456"}, admin.id)
    session.expire_all()
    neu = session.get(Kontakt, firma.id)
    assert neu.telefon == "0123 456" and neu.rabatt_bp == 1250
    assert len(neu.ansprechpartner) == 2 and len(neu.kontaktwege) == 2


@pytest.mark.parametrize(
    "falsch, meldung",
    [
        ({"ansprechpartner-0-email": "quatsch"}, "E-Mail"),
        ({"ansprechpartner-3-funktion": ""}, "Name oder Funktion"),
        ({"ansprechpartner-3-email": ""}, "fehlt die Adresse"),
        ({"ansprechpartner-0-belege_per_mail": "y"}, "nur ein Ansprechpartner"),
        ({"kontaktwege-0-wert": "javascript:alert(1)"}, "Webadresse"),
        ({"kontaktwege-1-wert": "keine mail"}, "E-Mail"),
        ({"rabatt": "120"}, "zwischen 0 und 100"),
        ({"skonto_tage": "40"}, "Zahlungsziel"),
        ({"skonto_tage": ""}, "Skonto"),
        ({"iban": "DE00370400440532013000"}, "IBAN"),
        ({"bic": "abc"}, "8 oder 11"),
        ({"gln": "4012345000008"}, "Prüfziffer"),
        ({"tag_liste": "x" * 41}, "40 Zeichen"),
    ],
)
def test_falsche_eingaben(angemeldet, session, bank, falsch, meldung):  # noqa: F811
    antwort = angemeldet.post("/kontakte/neu", data={**VOLL, **falsch})
    seite = text(antwort)
    assert "Location" not in antwort.headers
    fehler = " ".join(re.findall(r'feldfehler"[^>]*>([^<]+)', seite))
    assert meldung in fehler, fehler
    assert session.execute(select(Kontakt)).first() is None


def test_nummern_eindeutig_und_automatisch(angemeldet, firma, session):
    antwort = angemeldet.post("/kontakte/neu", data={**FIRMA, "kundennummer": "20500"})
    assert "hat schon Beispiel Bau GmbH" in text(antwort)
    angemeldet.post("/kontakte/neu", data={**FIRMA, "firmenname": "Muster und Söhne"})
    neu = session.execute(select(Kontakt).order_by(Kontakt.id.desc())).scalars().first()
    assert (neu.kundennummer, neu.lieferantennummer) == (20501, 80002)


def test_nummer_fest_mit_kundenkonto(angemeldet, firma, session):
    firma.portal_konto_seit = datetime.now(UTC)
    session.commit()
    antwort = angemeldet.post(
        f"/kontakte/{firma.id}/bearbeiten", data={**VOLL, "kundennummer": "20999"}
    )
    assert "Nummer bleibt deshalb fest" in text(antwort)


def test_neue_rechnung_uebernimmt_konditionen(firma, admin):
    r = neuer_entwurf(admin.id, kontakt=firma)
    assert r.empfaenger_zusatz == "Frau Erika Muster"
    assert (r.zahlungsziel_tage, r.skonto_bp, r.skonto_tage) == (30, 200, 10)
    assert r.positionen[0].rabatt_bp == 1250
    assert r.nachbemerkung.endswith("Lieferbedingungen: frei Haus")


def test_skonto_passt_nicht_zum_ziel(admin, bank, session):  # noqa: F811
    """Ist das Zahlungsziel später kürzer eingestellt, entsteht kein ungültiger Entwurf."""
    k = lege_kontakt_an({**FIRMA, "skonto_bp": 200, "skonto_tage": 10}, admin.id)
    bank.zahlungsziel_tage = 7
    session.commit()
    r = neuer_entwurf(admin.id, kontakt=k)
    assert (r.zahlungsziel_tage, r.skonto_bp or 0) == (7, 0)


def test_ohne_konditionen_bleibt_alles_wie_eingestellt(admin, bank):  # noqa: F811
    r = neuer_entwurf(admin.id, kontakt=lege_kontakt_an(FIRMA, admin.id))
    assert r.zahlungsziel_tage == bank.zahlungsziel_tage
    assert not r.skonto_bp and r.positionen[0].rabatt_bp == 0
    assert "Lieferbedingungen" not in (r.nachbemerkung or "")


def test_editor_kennt_konditionen(angemeldet, firma, admin):
    r = neuer_entwurf(admin.id)
    seite = text(angemeldet.get(f"/rechnungen/{r.id}/bearbeiten"))
    option = re.search(rf'<option value="{firma.id}"[^>]*>', seite).group(0)
    assert 'data-rabatt="12,5"' in option and 'data-ziel="30"' in option
    assert 'data-zusatz="Frau Erika Muster"' in option
    assert "data-standardziel=" in seite and 'id="kundenkonditionen"' in seite


def test_mail_geht_an_den_ansprechpartner(
    angemeldet,
    rechnung,  # noqa: F811
    session,
    mail_eingerichtet,  # noqa: F811
):
    k = session.get(Kontakt, rechnung.kontakt_id)
    daten = {**VOLL, "typ": "kunde"}
    del daten["lieferantennummer"]
    assert angemeldet.post(f"/kontakte/{k.id}/bearbeiten", data=daten).status_code == 302
    seite = text(angemeldet.get(f"/rechnungen/{rechnung.id}/senden"))
    an = re.search(r'<input[^>]*name="an"[^>]*>', seite).group(0)
    assert "rechnung@beispielbau.example" in an
    assert re.findall(r'data-adresse="([^"]+)"', seite) == [
        "rechnung@beispielbau.example",
        "info@beispielbau.example",
        "erika@beispielbau.example",
        "zentrale@beispielbau.example",
    ]


def test_lieferschein_an_die_lieferadresse(angemeldet, rechnung, session):  # noqa: F811
    k = session.get(Kontakt, rechnung.kontakt_id)
    k.liefer_strasse, k.liefer_plz, k.liefer_ort = "Baustelle 1", "54321", "Lagerort"
    k.liefer_land = "Deutschland"
    session.commit()
    angemeldet.post(f"/rechnungen/{rechnung.id}/lieferschein")
    ls = session.execute(select(Rechnung).where(Rechnung.belegart == "lieferschein")).scalar_one()
    assert ls.empfaenger_name == rechnung.empfaenger_name
    assert (ls.empfaenger_strasse, ls.empfaenger_ort) == ("Baustelle 1", "Lagerort")
    assert "Baustelle 1" in pdf_text(angemeldet.get(f"/rechnungen/{ls.id}/pdf").data)
    assert session.get(Rechnung, rechnung.id).empfaenger_strasse != "Baustelle 1"


def test_suche_und_tags(angemeldet, firma, admin):
    lege_kontakt_an({**FIRMA, "firmenname": "Andere GmbH"}, admin.id)
    for begriff in ("Muster", "zentrale@", "stammk", "erika@"):
        assert firma in suche_kontakte(begriff), begriff
    assert suche_kontakte("", tag="Bau") == [firma]
    assert firma in suche("Erika Muster")["kontakte"]
    seite = text(angemeldet.get("/kontakte?tag=Bau"))
    assert "Beispiel Bau GmbH" in seite and "Andere GmbH" not in seite
    assert 'name="tag" value="Bau"' in seite


def test_fenster_im_beleg_kennt_die_bereiche(angemeldet, session, bank):  # noqa: F811
    antwort = angemeldet.post(
        "/kontakte/fenster/anlegen",
        data={
            **FIRMA,
            "ansprechpartner-0-nachname": "Muster",
            "ansprechpartner-0-auf_beleg": "y",
            "rabatt": "5",
        },
    )
    assert 'data-zusatz="Muster"' in text(antwort) and 'data-rabatt="5"' in text(antwort)
    assert session.execute(select(Kontakt)).scalar_one().ansprechpartner[0].nachname == "Muster"


def test_wechsel_export(angemeldet, firma):
    wechsel = herunterladen(angemeldet)
    personen = wechsel.read("Stammdaten/Ansprechpartner.csv").decode("utf-8-sig")
    assert "20500;80001;Beispiel Bau GmbH;Frau;Erika;Muster" in personen
    kunden = wechsel.read("Stammdaten/Kunden.csv").decode("utf-8-sig")
    assert IBAN in kunden and "frei Haus" in kunden and "12,5" in kunden


def test_gesamtexport_enthaelt_die_neuen_tabellen():
    assert {"ansprechpartner", "kontaktweg"} <= set(TABELLEN)


def test_gln_in_der_e_rechnung():
    kaeufer = Partei("Beispiel Bau", "Musterweg 5", None, "12345", "Musterstadt", "Deutschland")
    kaeufer.gln = "4012345000009"
    rechnung_mit_gln = stoff(kaeufer=kaeufer)
    assert pruefe(rechnung_mit_gln) == []
    xml = baue_xml(rechnung_mit_gln)
    assert [m for m in pruefe_regeln(xml) if m.schwer] == []
    assert (
        wert(baum(xml), "//ram:BuyerTradeParty/ram:GlobalID[@schemeID='0088']") == "4012345000009"
    )
