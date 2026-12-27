"""KI-Funktionen mit dem echten SDK gegen einen nachgebauten Server. Es geht nichts ins Internet."""

import base64
import io
import json
from datetime import date
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select
from weasyprint import HTML

from app.domain.ki_beleg import KategorieInfo, antwortformat, pruefe
from app.domain.rollen import Rolle
from app.models import Buchung, Kategorie, Kontakt, Protokoll
from app.services import ki, ki_belege, ki_chat
from app.services.belege import lade_hoch, vorschlag_fuer_formular
from app.services.einrichtung import aktuelles_gewerbe
from tests.conftest import ADMIN_PASSWORT, neuer_nutzer
from tests.ki_hilfe import BELEG, SCHLUESSEL, KiServer

KATEGORIEN = [
    KategorieInfo(1, "Waren und Material", "ausgabe"),
    KategorieInfo(2, "Dienstleistung", "einnahme"),
]
ZAHLUNGSARTEN = ["ueberweisung", "karte", "bar"]
HEUTE = date(2026, 12, 1)


def pdf(text: str = "Beleg") -> bytes:
    return HTML(string=f"<p>{text}</p>").write_pdf()


@pytest.fixture
def server(monkeypatch):
    s = KiServer()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", s.adresse)
    yield s
    s.beende()


@pytest.fixture
def mit_app(app, admin):
    alt = app.config["TEXTERKENNUNG"]
    app.config["TEXTERKENNUNG"] = False
    with app.app_context():
        yield
    app.config["TEXTERKENNUNG"] = alt


@pytest.fixture
def ki_an(server, admin, mit_app):
    ki.speichere(
        {"schluessel": SCHLUESSEL, "modell": ki.STANDARD, "belege": True, "chat": True}, admin.id
    )
    return server


# ---------- Antwort prüfen (ohne Netzwerk) ----------


def test_antwort_wird_zu_geprueften_werten():
    e = pruefe(BELEG, KATEGORIEN, ZAHLUNGSARTEN, HEUTE)
    assert (e.art, e.partner, e.belegnummer) == ("ausgabe", "Muster Baumarkt GmbH", "2026-555")
    assert (e.betrag_cent, e.belegdatum) == (2380, date(2026, 10, 14))
    assert (e.kategorie_id, e.zahlungsart, e.bezahlt_am) == (1, "karte", date(2026, 10, 14))
    assert e.hinweise == []


@pytest.mark.parametrize(
    ("betrag", "cent"),
    [("0.29", 29), ("1234.5", 123450), ("-19.99", 1999), ("70", 7000)]
    + [(b, None) for b in ("1.234,56", "23,80", "0", "1e5", "NaN", 23.8, None, "99999999999")],
)
def test_betrag_nur_eindeutig_und_in_ganzen_cent(betrag, cent):
    assert pruefe({**BELEG, "betrag": betrag}, KATEGORIEN, ZAHLUNGSARTEN, HEUTE).betrag_cent == cent


@pytest.mark.parametrize("tag", ["14.10.2026", "2026-13-01", "1999-12-31", "2027-06-01", None, 5])
def test_unplausibles_datum_faellt_weg(tag):
    antwort = {**BELEG, "belegdatum": tag, "bezahlt_am": tag}
    e = pruefe(antwort, KATEGORIEN, ZAHLUNGSARTEN, HEUTE)
    assert e.belegdatum is None and e.bezahlt_am is None


def test_kategorie_muss_zur_art_passen():
    antwort = {**BELEG, "art": "einnahme"}
    assert pruefe(antwort, KATEGORIEN, ZAHLUNGSARTEN, HEUTE).kategorie_id is None
    antwort["kategorie"] = "Dienstleistung"
    assert pruefe(antwort, KATEGORIEN, ZAHLUNGSARTEN, HEUTE).kategorie_id == 2
    assert pruefe({**BELEG, "kategorie": "Erfunden"}, KATEGORIEN, [], HEUTE).kategorie_id is None


def test_nicht_bezahlt_heisst_keine_zahlung():
    e = pruefe({**BELEG, "bezahlt": False}, KATEGORIEN, ZAHLUNGSARTEN, HEUTE)
    assert e.zahlungsart is None and e.bezahlt_am is None


def test_fremde_waehrung_wird_nie_als_euro_eingetragen():
    e = pruefe({**BELEG, "waehrung": "USD"}, KATEGORIEN, ZAHLUNGSARTEN, HEUTE)
    assert e.betrag_cent is None
    assert "23,80 USD" in e.hinweise[0]


def test_hinweise_zu_anschaffung_und_unsicherem():
    antwort = {**BELEG, "anschaffung": True, "unsicher": ["betrag", "betrag", "quatsch"]}
    text = " ".join(pruefe(antwort, KATEGORIEN, ZAHLUNGSARTEN, HEUTE).hinweise)
    assert "abgeschrieben" in text and "genau ansehen: Betrag." in text


def test_leere_antwort_gibt_leeren_vorschlag():
    e = pruefe({}, KATEGORIEN, ZAHLUNGSARTEN, HEUTE)
    assert (e.art, e.partner, e.betrag_cent, e.kategorie_id) == ("ausgabe", None, None, None)


def test_antwortformat_ist_streng():
    schema = antwortformat(KATEGORIEN, ZAHLUNGSARTEN)["schema"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])


# ---------- Vorschlag zusammenführen ----------


def test_erechnung_behaelt_ihre_werte():
    e = pruefe(BELEG, KATEGORIEN, ZAHLUNGSARTEN, HEUTE)
    bisher = {"quelle": "zugferd", "lieferant": "Aus Datei", "betrag_cent": 999, "datum": None}
    v = ki_belege.ergaenze(bisher, e)
    assert (v["quelle"], v["lieferant"], v["betrag_cent"]) == ("zugferd", "Aus Datei", 999)
    assert (v["datum"], v["kategorie_id"]) == ("2026-10-14", 1)


def test_uneinigkeit_beim_betrag_wird_gemeldet():
    e = pruefe(BELEG, KATEGORIEN, ZAHLUNGSARTEN, HEUTE)
    v = ki_belege.ergaenze({"quelle": "ocr", "betrag_cent": 123800}, e)
    assert v["betrag_cent"] == 2380
    assert "KI (23,80 €) und Texterkennung (1.238,00 €)" in v["hinweis"]


# ---------- Beleg auslesen ----------


def test_ohne_schluessel_geht_nichts_hinaus(server, admin, mit_app):
    beleg = lade_hoch("bon.pdf", pdf(), admin.id, mit_ki=True)
    assert beleg.ki_status is None
    assert ki_belege.arbeite_ab() == 0
    assert server.anfragen == [] and server.kopfzeilen == []


def test_beleg_wird_vollstaendig_ausgefuellt(ki_an, admin):
    beleg = lade_hoch("bon.pdf", pdf("Schrauben"), admin.id, mit_ki=True)
    assert beleg.ki_status == "wartet"
    assert ki_belege.arbeite_ab() == 1
    assert beleg.ki_status == "fertig" and beleg.ki_fehler is None
    daten = vorschlag_fuer_formular(beleg)
    assert daten["betrag_cent"] == 2380 and daten["beschreibung"] == "Schrauben und Dübel"
    assert db_name(daten["kategorie_id"]) == "Waren und Material"

    anfrage, kopf = ki_an.anfragen[0], ki_an.kopfzeilen[0]
    assert anfrage["model"] == "claude-opus-5-6" and anfrage["fallbacks"] == "default"
    assert anfrage["messages"][0]["content"][0]["type"] == "document"
    assert "thinking" not in anfrage and "temperature" not in anfrage
    assert SCHLUESSEL in " ".join(kopf.values())


def db_name(kategorie_id):
    from app.extensions import db

    return db.session.get(Kategorie, kategorie_id).name


def test_haiku_ohne_ausweichmodell(ki_an, admin):
    ki.speichere({"modell": "claude-haiku-5-5", "belege": True, "chat": True}, admin.id)
    lade_hoch("bon.pdf", pdf(), admin.id, mit_ki=True)
    ki_belege.arbeite_ab()
    assert ki_an.anfragen[0]["model"] == "claude-haiku-5-5"
    assert "fallbacks" not in ki_an.anfragen[0]


def test_import_geht_nie_an_die_ki(ki_an, admin):
    assert lade_hoch("archiv.pdf", pdf("Archiv"), admin.id).ki_status is None
    assert ki_belege.arbeite_ab() == 0


@pytest.mark.parametrize(
    ("antwort", "text"),
    [
        ((401, "authentication_error"), "lehnt den API-Schlüssel ab"),
        ((404, "not_found_error"), "anderes wählen"),
        ((400, "invalid_request_error"), "nicht verarbeiten"),
        ("kein json", "nicht richtig geantwortet"),
        ("[]", "nicht richtig geantwortet"),
    ],
)
def test_fehler_stehen_verstaendlich_am_beleg(ki_an, admin, antwort, text):
    ki_an.antworten = [antwort]
    beleg = lade_hoch("bon.pdf", pdf(), admin.id, mit_ki=True)
    ki_belege.arbeite_ab()
    assert beleg.ki_status == "fehler" and text in beleg.ki_fehler
    assert SCHLUESSEL not in beleg.ki_fehler


@pytest.mark.parametrize("ende", ["refusal", "max_tokens", "schema_enforcement_failed"])
def test_unfertige_antwort_wird_nicht_uebernommen(ki_an, admin, ende):
    ki_an.stop_reason = ende
    beleg = lade_hoch("bon.pdf", pdf(), admin.id, mit_ki=True)
    ki_belege.arbeite_ab()
    assert beleg.ki_status == "fehler"
    assert not (beleg.vorschlag or {}).get("ki")


def test_ein_fehler_haelt_die_anderen_nicht_auf(ki_an, admin):
    ki_an.antworten = [(400, "invalid_request_error")]
    erster = lade_hoch("a.pdf", pdf("eins"), admin.id, mit_ki=True)
    zweiter = lade_hoch("b.pdf", pdf("zwei"), admin.id, mit_ki=True)
    assert ki_belege.arbeite_ab() == 2
    assert (erster.ki_status, zweiter.ki_status) == ("fehler", "fertig")


def test_verworfener_beleg_wird_nicht_gelesen(ki_an, admin, session):
    beleg = lade_hoch("bon.pdf", pdf(), admin.id, mit_ki=True)
    beleg.verworfen = True
    session.commit()
    assert ki_belege.arbeite_ab() == 0


def test_kontakt_wird_trotz_rechtsform_gefunden(ki_an, admin, session):
    session.add(
        Kontakt(
            lieferantennummer=70001, ist_lieferant=True, art="firma", firmenname="Muster Baumarkt"
        )
    )
    session.commit()
    beleg = lade_hoch("bon.pdf", pdf(), admin.id, mit_ki=True)
    ki_belege.arbeite_ab()
    daten = vorschlag_fuer_formular(beleg)
    assert session.get(Kontakt, daten["kontakt_id"]).name == "Muster Baumarkt"
    session.add(
        Kontakt(
            lieferantennummer=70002,
            ist_lieferant=True,
            art="firma",
            firmenname="Muster Baumarkt GmbH",
        )
    )
    session.commit()
    assert not vorschlag_fuer_formular(beleg).get("kontakt_id")  # zwei gleiche: Nutzer wählt


# ---------- Oberfläche ----------


def test_belegseite_vor_und_nach_dem_auslesen(ki_an, admin, angemeldet, session):
    beleg = lade_hoch("bon.pdf", pdf(), admin.id, mit_ki=True)
    seite = angemeldet.get(f"/belege/{beleg.id}").get_data(as_text=True)
    assert "Die KI liest den Beleg" in seite and "ki_beleg.js" in seite
    assert angemeldet.get(f"/belege/{beleg.id}/ki").json == {"status": "wartet", "fehler": None}
    ki_belege.arbeite_ab()
    seite = angemeldet.get(f"/belege/{beleg.id}").get_data(as_text=True)
    assert "KI-Erkennung vorausgefüllt" in seite and "Noch einmal mit KI lesen" in seite
    assert "Muster Baumarkt GmbH" in seite and "23,80" in seite
    assert session.scalar(select(Buchung)) is None  # nie von selbst gebucht


def test_beleg_von_hand_an_die_ki_geben(ki_an, admin, angemeldet):
    beleg = lade_hoch("alt.pdf", pdf(), admin.id)
    assert "Mit KI ausfüllen" in angemeldet.get(f"/belege/{beleg.id}").get_data(as_text=True)
    angemeldet.post(f"/belege/{beleg.id}/ki")
    assert beleg.ki_status == "wartet"


def test_einstellungen_speichern_pruefen_loeschen(server, angemeldet, session):
    daten = {"modell": "claude-sonnet-5-6", "belege": "y", "chat": "y", "schluessel": SCHLUESSEL}
    seite = angemeldet.post("/einstellungen/ki", data=daten, follow_redirects=True)
    text = seite.get_data(as_text=True)
    assert "Testmodell ist bereit" in text and SCHLUESSEL not in text
    g = aktuelles_gewerbe()
    assert g.ki_modell == "claude-sonnet-5-6" and SCHLUESSEL not in g.ki_schluessel
    protokolle = session.scalars(select(Protokoll).where(Protokoll.aktion == "ki_einstellungen"))
    assert SCHLUESSEL not in json.dumps([p.details for p in protokolle])

    angemeldet.post("/einstellungen/ki", data={"modell": "claude-sonnet-5-6", "belege": "y"})
    assert g.ki_schluessel and g.ki_belege and not g.ki_chat  # leeres Feld behält den Schlüssel
    angemeldet.post("/einstellungen/ki", data={"modell": "claude-sonnet-5-6", "loeschen": "y"})
    assert g.ki_schluessel is None


def test_falscher_schluessel_wird_gemeldet(server, angemeldet):
    server.antworten = [(401, "authentication_error")]
    daten = {"modell": ki.STANDARD, "schluessel": SCHLUESSEL}
    seite = angemeldet.post("/einstellungen/ki", data=daten, follow_redirects=True)
    assert "lehnt den API-Schlüssel ab" in seite.get_data(as_text=True)


@pytest.mark.parametrize(
    "daten",
    [
        {"modell": "gpt-irgendwas"},
        {"modell": ki.STANDARD, "schluessel": "falsch"},
        {"modell": ki.STANDARD, "schluessel": "sk-ant-admin01-0123456789abcdef"},
    ],
)
def test_ungueltige_einstellungen(angemeldet, daten):
    assert angemeldet.post("/einstellungen/ki", data=daten).status_code == 422
    assert aktuelles_gewerbe().ki_schluessel is None


def test_nur_admin_aendert_die_ki(client, admin, session):
    neuer_nutzer(session, "lesen@example.com", Rolle.STEUERBERATER)
    client.post("/anmelden", data={"email": "lesen@example.com", "passwort": ADMIN_PASSWORT})
    assert client.get("/einstellungen/ki").status_code == 403
    assert client.post("/einstellungen/ki/test").status_code == 403
    seite = client.get("/").get_data(as_text=True)
    assert "chat-hilfe" in seite and "nur ein Admin" in seite


# ---------- Chat-Hilfe ----------


def frage(client, text="Was ist eine EÜR?", seite="/belege?q=Geheim", verlauf=()):
    verlauf = [*verlauf, {"rolle": "frage", "text": text}]
    antwort = client.post("/chat-hilfe", json={"verlauf": verlauf, "seite": seite})
    return antwort, [json.loads(z) for z in antwort.get_data(as_text=True).splitlines() if z]


def test_chat_symbol_fuehrt_ohne_schluessel_zu_den_einstellungen(angemeldet):
    for pfad in ("/", "/rechnungen", "/belege", "/einstellungen/firma"):
        seite = angemeldet.get(pfad).get_data(as_text=True)
        assert "API-Schlüssel eintragen" in seite and 'href="/einstellungen/ki"' in seite, pfad
    assert angemeldet.post("/chat-hilfe", json={"verlauf": []}).status_code == 409


def test_chat_nicht_ohne_anmeldung(client, admin):
    assert "chat-hilfe" not in client.get("/anmelden").get_data(as_text=True)
    assert client.post("/chat-hilfe", json={}).status_code in (302, 401)


def test_chat_antwortet_stueckweise_mit_quellen(ki_an, angemeldet):
    ki_an.chattext = "Die EÜR stellt Einnahmen und Ausgaben gegenüber."
    ki_an.quellen = [("https://www.elster.de/x", "ELSTER"), ("javascript:alert(1)", "böse")]
    antwort, teile = frage(angemeldet)
    assert antwort.mimetype == "application/x-ndjson"
    assert antwort.headers["X-Accel-Buffering"] == "no"
    assert "".join(t.get("text", "") for t in teile) == ki_an.chattext
    assert len([t for t in teile if "text" in t]) > 1
    quellen = [{"adresse": "https://www.elster.de/x", "titel": "ELSTER"}]
    assert {"quellen": quellen} in teile and teile[-1] == {"fertig": True}
    gesendet = json.dumps(ki_an.anfragen[0], ensure_ascii=False)
    assert "Geöffnete Seite: /belege)" in gesendet and "Geheim" not in gesendet


def test_chat_schickt_keine_betriebsdaten(ki_an, angemeldet, session):
    session.add(
        Kontakt(kundennummer=10001, ist_kunde=True, art="firma", firmenname="Kundin Beispielhaft")
    )
    session.commit()
    frage(angemeldet)
    gesendet = json.dumps(ki_an.anfragen[0], ensure_ascii=False)
    for geheim in ("Beispielhaft", "Musterwerkstatt", "Mustermann", "12/345/67890"):
        assert geheim not in gesendet


def test_chat_ohne_websuche_wenn_das_konto_sie_sperrt(ki_an, angemeldet):
    ki_an.antworten = [(400, "invalid_request_error")]
    _, teile = frage(angemeldet)
    assert "".join(t.get("text", "") for t in teile) == "Testantwort"
    assert "tools" in ki_an.anfragen[0] and "tools" not in ki_an.anfragen[1]


def test_chat_fehler_kommt_als_meldung(ki_an, angemeldet):
    ki_an.antworten = [(401, "authentication_error")]
    antwort, teile = frage(angemeldet)
    assert antwort.status_code == 200
    assert any("lehnt den API-Schlüssel ab" in t.get("fehler", "") for t in teile)


def test_verlauf_wird_geprueft():
    n = [{"rolle": "antwort", "text": "Hallo"}, {"rolle": "frage", "text": " Und? "}]
    assert ki_chat.lies_verlauf(n) == [{"role": "user", "content": "Und?"}]
    lang = [{"rolle": "frage" if i % 2 == 0 else "antwort", "text": str(i)} for i in range(61)]
    gekuerzt = ki_chat.lies_verlauf(lang)
    assert len(gekuerzt) <= ki_chat.MAX_NACHRICHTEN and gekuerzt[0]["role"] == "user"
    for schlecht in ([], "x", None, [1], [{"rolle": "system", "text": "x"}], n[:1]):
        with pytest.raises(ki.KiFehler):
            ki_chat.lies_verlauf(schlecht)
    with pytest.raises(ki.KiFehler):
        ki_chat.lies_verlauf([{"rolle": "frage", "text": "x" * 6001}])


def test_seitenliste_der_chat_hilfe_stimmt(angemeldet):
    """Die Chat-Hilfe verlinkt nur Seiten, die es gibt."""
    for pfad, _ in ki_chat.SEITEN:
        assert angemeldet.get(pfad).status_code == 200, pfad


# ---------- Bilder und E-Rechnungen ----------


def _foto(breite: int, hoehe: int, drehung: int = 1, **weitere) -> bytes:
    bild = Image.effect_noise((breite, hoehe), 20).convert("RGB")
    exif = Image.Exif()
    exif[0x0112] = drehung
    puffer = io.BytesIO()
    bild.save(puffer, format="JPEG", quality=80, exif=exif, **weitere)
    return puffer.getvalue()


def _gesendetes_bild(server) -> Image.Image:
    block = server.anfragen[-1]["messages"][0]["content"][0]
    assert block["type"] == "image" and block["source"]["media_type"] == "image/jpeg"
    return Image.open(io.BytesIO(base64.b64decode(block["source"]["data"])))


@pytest.mark.parametrize("progressiv", [False, True])
def test_grosses_handyfoto_wird_verkleinert_und_gedreht(ki_an, admin, progressiv):
    foto = _foto(4000, 3000, drehung=6, progressive=progressiv)
    beleg = lade_hoch("foto.jpg", foto, admin.id, mit_ki=True)
    ki_belege.arbeite_ab()
    assert beleg.ki_status == "fertig", beleg.ki_fehler
    breite, hoehe = _gesendetes_bild(ki_an).size
    assert hoehe == ki_belege.MAX_KANTE and breite < hoehe


def test_kleines_foto_geht_unveraendert_hinaus(ki_an, admin):
    lade_hoch("foto.jpg", _foto(600, 800), admin.id, mit_ki=True)
    ki_belege.arbeite_ab()
    assert _gesendetes_bild(ki_an).size == (600, 800)


def test_erechnung_geht_als_text_und_behaelt_ihre_werte(ki_an, admin):
    xml = (Path(__file__).parent / "dateien" / "zugferd_cii.xml").read_bytes()
    beleg = lade_hoch("rechnung.xml", xml, admin.id, mit_ki=True)
    vorher = dict(beleg.vorschlag)
    ki_belege.arbeite_ab()
    assert beleg.ki_status == "fertig", beleg.ki_fehler
    assert ki_an.anfragen[0]["messages"][0]["content"][0]["type"] == "text"
    for feld in ("lieferant", "belegnummer", "datum", "betrag_cent"):
        assert beleg.vorschlag[feld] == vorher[feld]
    assert beleg.vorschlag["kategorie_id"]


def test_pdf_mit_zu_vielen_seiten(ki_an, admin):
    inhalt = HTML(string="<p style='break-after: page'>x</p>" * 22).write_pdf()
    beleg = lade_hoch("dick.pdf", inhalt, admin.id, mit_ki=True)
    ki_belege.arbeite_ab()
    assert beleg.ki_status == "fehler" and "20 Seiten" in beleg.ki_fehler
    assert ki_an.anfragen == []
