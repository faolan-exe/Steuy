"""Ausgangsbeleg: Rechnung ohne Name und Anschrift des Kunden bis 250 € brutto (§ 33 UStDV)."""

import pytest
from sqlalchemy import select

from app.domain.rechnung import KLEINBETRAG_CENT, fehlende_pflichtangaben
from app.models import Rechnung, Zahlung
from app.services.rechnungen import NichtFinalisierbar, finalisiere, neuer_entwurf
from tests.test_rechnungen import auftritt, bank, kunde, pdf_text, speichern  # noqa: F401

OHNE_KUNDE = {
    "kontakt_id": "",
    "empfaenger_name": "",
    "empfaenger_strasse": "",
    "empfaenger_plz": "",
    "empfaenger_ort": "",
}


def _pflicht(**anders):
    daten = {
        "absender_name": "Musterwerkstatt",
        "absender_anschrift": "Hauptstraße 1, 12345 Musterstadt",
        "empfaenger_name": None,
        "empfaenger_anschrift": None,
        "rechnungsdatum": "2026-12-21",
        "leistung_von": "2026-12-21",
        "hinweis_steuerbefreiung": "Gemäß § 19 UStG wird keine Umsatzsteuer berechnet.",
        "positionen_mit_betrag": 1,
    }
    return fehlende_pflichtangaben(**(daten | anders))


@pytest.mark.parametrize(
    ("betrag", "ohne_empfaenger_ok"),
    [(KLEINBETRAG_CENT, True), (KLEINBETRAG_CENT + 1, False), (-KLEINBETRAG_CENT, True)],
)
def test_kleinbetragsgrenze(betrag, ohne_empfaenger_ok):
    fehlend = _pflicht(kleinbetrag_cent=betrag)
    assert (fehlend == []) is ohne_empfaenger_ok
    if not ohne_empfaenger_ok:
        assert "bis 250,00 € brutto" in fehlend[0]


def test_angebot_braucht_immer_einen_empfaenger():
    assert "Empfänger fehlt." in _pflicht(kleinbetrag_cent=None)


def test_rechnung_bis_250_ohne_kunden(angemeldet, admin, kunde, bank, app, session):  # noqa: F811
    rechnung = neuer_entwurf(admin.id)
    speichern(angemeldet, rechnung, kunde, **OHNE_KUNDE)
    assert rechnung.summe_cent == 15220 and not rechnung.empfaenger_name
    with app.app_context():
        assert finalisiere(rechnung, admin.id).nummer == "RE0001"
    pdf = pdf_text(angemeldet.get(f"/rechnungen/{rechnung.id}/pdf").data)
    assert "RE0001" in pdf and "152,20 €" in pdf


def test_rechnung_ueber_250_braucht_kunden(angemeldet, admin, kunde, bank, app):  # noqa: F811
    rechnung = neuer_entwurf(admin.id)
    speichern(angemeldet, rechnung, kunde, **OHNE_KUNDE, **{"pos-0-preis": "300,00"})
    with app.app_context(), pytest.raises(NichtFinalisierbar) as fehler:
        finalisiere(rechnung, admin.id)
    assert any("bis 250,00 € brutto" in f for f in fehler.value.fehler)


def test_ohne_empfaenger_keine_e_rechnung(angemeldet, admin, kunde, bank, app, session):  # noqa: F811
    bank.e_rechnung = True
    bank.telefon = "0221 123456"
    session.commit()
    rechnung = neuer_entwurf(admin.id)
    speichern(angemeldet, rechnung, kunde, **OHNE_KUNDE)
    with app.app_context():
        finalisiere(rechnung, admin.id)
    assert rechnung.xml_sha256 is None
    # Gegenprobe: mit Kunde entsteht unter denselben Einstellungen eine E-Rechnung
    mit_kunde = neuer_entwurf(admin.id)
    speichern(angemeldet, mit_kunde, kunde)
    with app.app_context():
        finalisiere(mit_kunde, admin.id)
    assert mit_kunde.xml_sha256


def test_knopf_ausgangsbeleg_und_sofort_bar_bezahlt(angemeldet, admin, kunde, bank, session):  # noqa: F811
    antwort = angemeldet.post("/rechnungen/neu", data={"ausgangsbeleg": "1"})
    rechnung = session.execute(select(Rechnung)).scalar_one()
    assert antwort.status_code == 302 and rechnung.ausgangsbeleg
    editor = angemeldet.get(f"/rechnungen/{rechnung.id}/bearbeiten").get_data(as_text=True)
    assert "Ausgangsbeleg erstellen" in editor and "freiwillig bis 250,00 €" in editor
    speichern(angemeldet, rechnung, kunde, **OHNE_KUNDE, rechnungsdatum="2026-12-01")
    vorschau = angemeldet.get(f"/rechnungen/{rechnung.id}/vorschau").get_data(as_text=True)
    assert 'name="bezahlt" value="y" checked' in vorschau
    angemeldet.post(
        f"/rechnungen/{rechnung.id}/finalisieren", data={"bezahlt": "y", "zahlungsart": "bar"}
    )
    zahlung = session.execute(select(Zahlung)).scalar_one()
    assert (zahlung.betrag_cent, zahlung.zahlungsart, f"{zahlung.datum:%d.%m.%Y}") == (
        15220,
        "bar",
        "01.12.2026",
    )
    assert rechnung.status == "bezahlt"


def test_normale_rechnung_ohne_haken_bleibt_offen(angemeldet, admin, kunde, bank, session):  # noqa: F811
    rechnung = neuer_entwurf(admin.id)
    speichern(angemeldet, rechnung, kunde)
    vorschau = angemeldet.get(f"/rechnungen/{rechnung.id}/vorschau").get_data(as_text=True)
    assert 'name="bezahlt" value="y">' in vorschau  # angeboten, aber nicht angehakt
    angemeldet.post(f"/rechnungen/{rechnung.id}/finalisieren", data={})
    assert rechnung.status == "offen" and session.execute(select(Zahlung)).first() is None


def test_knoepfe_in_liste_und_dashboard(angemeldet):
    assert 'name="ausgangsbeleg" value="1"' in angemeldet.get("/rechnungen").get_data(as_text=True)
    assert "Ausgangsbeleg (ohne Kunde)" in angemeldet.get("/").get_data(as_text=True)


NUR_NAME = OHNE_KUNDE | {"empfaenger_name": "Max Muster"}


@pytest.mark.parametrize("e_rechnung", [False, True])
def test_nur_name_bis_250_auch_mit_e_rechnung(
    angemeldet,
    admin,
    kunde,  # noqa: F811
    bank,  # noqa: F811
    app,
    session,
    e_rechnung,
):
    """Nur ein Name, keine Anschrift: geht bis 250 €. Mit eingeschalteter E-Rechnung entsteht
    dann nur das PDF, statt dass die Prüfung der E-Rechnung die fehlende Anschrift bemängelt."""
    bank.e_rechnung = e_rechnung
    bank.telefon = "0221 123456"
    session.commit()
    rechnung = neuer_entwurf(admin.id, ausgangsbeleg=True)
    speichern(angemeldet, rechnung, kunde, **NUR_NAME)
    vorschau = angemeldet.get(f"/rechnungen/{rechnung.id}/vorschau").get_data(as_text=True)
    assert "Vor dem Finalisieren fehlt noch" not in vorschau
    assert ("keine E-Rechnung" in vorschau) is e_rechnung
    with app.app_context():
        assert finalisiere(rechnung, admin.id).nummer == "RE0001"
    assert rechnung.xml_sha256 is None
    pdf = pdf_text(angemeldet.get(f"/rechnungen/{rechnung.id}/pdf").data)
    assert "Max Muster" in pdf


def test_nur_name_ueber_250_braucht_anschrift(angemeldet, admin, kunde, bank, app):  # noqa: F811
    rechnung = neuer_entwurf(admin.id)
    speichern(angemeldet, rechnung, kunde, **NUR_NAME, **{"pos-0-preis": "300,00"})
    with app.app_context(), pytest.raises(NichtFinalisierbar) as fehler:
        finalisiere(rechnung, admin.id)
    assert any(f.startswith("Anschrift des Empfängers") for f in fehler.value.fehler)
    assert any("bis 250,00 € brutto" in f for f in fehler.value.fehler)
