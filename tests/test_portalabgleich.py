# ruff: noqa: F811
"""Abgleich mit dem getrennten Kundenportal, gegen das echte Portal geprüft.

Das Portal ist ein eigenes Projekt. Liegt es neben diesem Ordner (oder unter
STEUY_PORTAL_PFAD), laufen beide Anwendungen im Test zusammen: steuy schiebt Belege hinein,
ein Kunde klickt sich durchs Portal, steuy holt die Ereignisse ab. Ohne das Portal werden diese
Tests übersprungen. Alle Namen und Werte sind erfunden.
"""

import base64
import http.client
import io
import json
import os
import re
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from sqlalchemy import delete as sa_delete
from sqlalchemy import func, select

from app.models import (
    Gewerbe,
    Kontakt,
    Kundenanfrage,
    Kundenlink,
    PortalStand,
    Protokoll,
    Rechnung,
    Zahlungsmeldung,
)
from app.services import (
    ablage,
    kundenportal,
    portalabgleich,
    portalereignisse,
    portalverbindung,
)
from app.services.geheimnis import verschluessele
from app.services.mail import ausgang
from app.services.rechnungen import finalisiere, kopiere_beleg, neuer_entwurf
from tests.test_angebote import HEUTE
from tests.test_email import mail_eingerichtet  # noqa: F401
from tests.test_rechnungen import auftritt, bank, kunde, speichern  # noqa: F401

PFAD = Path(os.environ.get("STEUY_PORTAL_PFAD") or Path(__file__).parents[2] / "Steuy-Kundenportal")
pytestmark = pytest.mark.skipif(
    not (PFAD / "portal" / "__init__.py").is_file(), reason="Das Kundenportal liegt nicht daneben"
)
ADRESSE = "https://portal.musterwerkstatt.example"


@pytest.fixture(autouse=True)
def ohne_pause(monkeypatch):
    """Die Sicherung „nach einem Fehlschlag eine Weile nicht warten“ gilt je Prozess. Zwischen
    Tests darf sie nicht stehen bleiben."""
    monkeypatch.setattr(portalabgleich, "_pause_bis", 0.0)


@pytest.fixture
def portal(app, monkeypatch):
    """Das echte Portal mit leerer Datenbank. Aufrufe von steuy landen direkt darin."""
    if str(PFAD) not in sys.path:
        sys.path.insert(0, str(PFAD))
    from portal import create_app
    from portal.config import TestConfig
    from portal.modelle import db as portal_db

    portal_app = create_app(TestConfig)
    portal_app.config["WARTE_SCHRITT"] = 0.01
    with portal_app.app_context():
        portal_db.drop_all()
        portal_db.create_all()
    steuy_seite = portal_app.test_client()
    aufrufe = []

    def sende(methode, adresse, pfad, inhalt, kopf, _zeitlimit):
        assert adresse == ADRESSE
        aufrufe.append((methode, pfad))
        antwort = steuy_seite.open(pfad, method=methode, data=inhalt or b"", headers=kopf)
        return antwort.status_code, antwort.data

    monkeypatch.setattr(portalverbindung, "_sende", sende)
    portal_app.aufrufe = aufrufe
    yield portal_app
    with portal_app.app_context():
        portal_db.session.remove()
        portal_db.drop_all()


@pytest.fixture
def verbunden(app, portal, session, admin, kunde, mail_eingerichtet):
    gewerbe = session.get(Gewerbe, 1)
    gewerbe.portal_adresse = ADRESSE
    with app.app_context():
        gewerbe.portal_schluessel = verschluessele(portal.config["KOPPLUNG_SCHLUESSEL"])
    gewerbe.portal_aktiv = gewerbe.portal_konten = gewerbe.portal_anfragen = True
    kontakt = session.get(Kontakt, kunde.id)
    kontakt.email = "kunde@cafe-sonnenschein.example"
    # steuy hat diesen Kunden schon einmal ins Portal gelegt: Nur zu solchen Kunden nimmt es
    # Meldungen aus dem Portal an
    session.add(PortalStand(art="kunde", kennung=str(kontakt.kundennummer), pruefsumme="x" * 64))
    session.commit()
    return gewerbe


def abgleich(app):
    with app.app_context():
        return portalabgleich.gleiche_ab()


def lege_rechnung(app, angemeldet, admin, kunde, **mehr):
    entwurf = neuer_entwurf(admin.id)
    speichern(angemeldet, entwurf, kunde, rechnungsdatum=date.today().isoformat(), **mehr)
    with app.app_context():
        return finalisiere(entwurf, admin.id)


def lege_angebot(app, angemeldet, admin, kunde, unterschrift=True):
    entwurf = neuer_entwurf(admin.id, "angebot")
    mehr = {"unterschrift_verlangt": "y"} if unterschrift else {}
    antwort = speichern(
        angemeldet,
        entwurf,
        kunde,
        rechnungsdatum=HEUTE.isoformat(),
        leistung_von="",
        qr_ueberweisung=None,
        titel="Angebot",
        **mehr,
    )
    assert antwort.status_code == 302
    with app.app_context():
        return finalisiere(entwurf, admin.id)


def link_von(app, beleg) -> str:
    """Der Link, wie er in der E-Mail steht. Legt ihn an, falls es noch keinen gibt."""
    with app.app_context():
        return kundenportal.url_fuer(beleg)


def schluessel_von(app, beleg) -> str:
    return link_von(app, beleg).rsplit("/", 1)[1]


def unterschrift() -> str:
    from PIL import Image, ImageDraw

    bild = Image.new("RGBA", (900, 300), (0, 0, 0, 0))
    ImageDraw.Draw(bild).line([(60, 200), (300, 80), (500, 220), (760, 90)], fill="black", width=4)
    puffer = io.BytesIO()
    bild.save(puffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(puffer.getvalue()).decode()


def gast(portal, schluessel, plz="50667"):
    """Ein Kunde im Portal, Postleitzahl bestätigt, als Gast."""
    client = portal.test_client()
    antwort = client.post(f"/b/{schluessel}", data={"plz": plz})
    assert antwort.status_code == 302, antwort.get_data(as_text=True)[:300]
    if antwort.headers["Location"].endswith("/konto"):
        client.post(f"/b/{schluessel}/konto", data={"wahl": "gast"})
    return client


# ---------- Hinschieben ----------


def test_links_zeigen_auf_das_getrennte_portal(app, angemeldet, admin, kunde, bank, verbunden):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    link = link_von(app, rechnung)
    assert link.startswith(ADRESSE + "/b/") and "/k/" not in link
    # Die eingebauten Seiten in steuy gibt es dann nicht mehr
    assert angemeldet.get(f"/k/{link.rsplit('/', 1)[1]}").status_code == 404


def test_beleg_kommt_im_portal_an_und_ist_dort_abrufbar(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    schluessel = schluessel_von(app, rechnung)
    ergebnis = abgleich(app)
    assert ergebnis.uebertragen >= 5 and not ergebnis.probleme  # Firma, Kunde, Beleg, PDF, Link
    kunde_im_portal = gast(portal, schluessel)
    seite = kunde_im_portal.get(f"/b/{schluessel}").get_data(as_text=True)
    assert rechnung.nummer in seite and "Musterwerkstatt" in seite and "Auftritt" in seite
    pdf = kunde_im_portal.get(f"/b/{schluessel}/datei/pdf")
    with app.app_context():
        assert pdf.data == ablage.lies(rechnung.pdf_sha256)
    gewerbe = session.get(Gewerbe, 1)
    session.refresh(gewerbe)
    assert gewerbe.portal_abgleich_am is not None and gewerbe.portal_fehler is None


def test_unveraendertes_wird_nicht_noch_einmal_uebertragen(
    app, angemeldet, admin, kunde, bank, verbunden, portal
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    link_von(app, rechnung)
    abgleich(app)
    portal.aufrufe.clear()
    ergebnis = abgleich(app)
    assert ergebnis.uebertragen == 0
    assert [m for m, _ in portal.aufrufe if m in ("PUT", "DELETE")] == []


def test_entwuerfe_und_belege_ohne_link_bleiben_in_steuy(
    app, angemeldet, admin, kunde, bank, verbunden, portal
):
    lege_rechnung(app, angemeldet, admin, kunde)  # festgeschrieben, aber nie verschickt
    entwurf = neuer_entwurf(admin.id)
    speichern(angemeldet, entwurf, kunde)
    abgleich(app)
    assert not any("/belege/" in pfad for _, pfad in portal.aufrufe)


def test_zahlung_in_steuy_erscheint_im_portal(
    app, angemeldet, admin, kunde, bank, verbunden, portal
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    schluessel = schluessel_von(app, rechnung)
    abgleich(app)
    angemeldet.post(
        f"/rechnungen/{rechnung.id}/zahlungen",
        data={
            "datum": date.today().isoformat(),
            "betrag": "50,00",
            "zahlungsart": "ueberweisung",
        },
    )
    abgleich(app)
    seite = gast(portal, schluessel).get(f"/b/{schluessel}").get_data(as_text=True)
    assert "Teilweise bezahlt" in seite and "50,00 €" in seite


def test_gesperrter_link_wird_im_portal_zurueckgezogen(
    app, angemeldet, admin, kunde, bank, verbunden, portal
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    alt = schluessel_von(app, rechnung)
    abgleich(app)
    assert portal.test_client().get(f"/b/{alt}").status_code == 200
    angemeldet.post(f"/rechnungen/{rechnung.id}/kundenlink")  # sperren und neu erzeugen
    abgleich(app)
    assert portal.test_client().get(f"/b/{alt}").status_code == 404
    neu = schluessel_von(app, rechnung)
    assert neu != alt and portal.test_client().get(f"/b/{neu}").status_code == 200


# ---------- Abholen: Angebot annehmen mit Unterschrift ----------


def test_angebot_im_portal_annehmen_mit_unterschrift(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    angebot = lege_angebot(app, angemeldet, admin, kunde)
    schluessel = schluessel_von(app, angebot)
    abgleich(app)
    kunde_im_portal = gast(portal, schluessel)
    assert "data-unterschrift" in kunde_im_portal.get(f"/b/{schluessel}").get_data(as_text=True)
    with app.app_context():
        ausgang().clear()
    seite = kunde_im_portal.get(f"/b/{schluessel}").get_data(as_text=True)
    kunde_im_portal.post(
        f"/b/{schluessel}/entscheiden",
        data={
            "stand": re.search(r'name="stand" value="([0-9a-f]{64})"', seite).group(1),
            "entscheidung": "annehmen",
            "name": "Clara Sonnenschein",
            "kommentar": "Gern im Januar",
            "verbindlich": "ja",
            "unterschrift": unterschrift(),
        },
    )
    ergebnis = abgleich(app)
    assert ergebnis.ereignisse >= 1
    session.expire_all()
    assert session.get(Rechnung, angebot.id).status == "angenommen"
    link = session.execute(select(Kundenlink)).scalar_one()
    assert link.entschieden_von == "Clara Sonnenschein" and link.kommentar == "Gern im Januar"
    with app.app_context():
        assert ablage.lies(link.unterschrift_sha256).startswith(b"\x89PNG")
        assert any("angenommen" in m["Subject"] for m in ausgang())
    eintrag = session.execute(
        select(Protokoll).where(Protokoll.aktion == "angebot_angenommen_online")
    ).scalar_one()
    assert eintrag.details["unterschrift"] == link.unterschrift_sha256
    assert eintrag.details["pdf"] == angebot.pdf_sha256
    # Beim nächsten Abgleich steht der bestätigte Stand im Portal
    abgleich(app)
    assert "Angenommen" in kunde_im_portal.get(f"/b/{schluessel}").get_data(as_text=True)


def test_annahme_ohne_unterschrift_wird_nicht_uebernommen(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    """Ein gehacktes Portal könnte eine Annahme ohne Unterschrift melden. steuy prüft selbst."""
    angebot = lege_angebot(app, angemeldet, admin, kunde)
    link_von(app, angebot)
    abgleich(app)
    link = session.execute(select(Kundenlink)).scalar_one()
    with app.app_context(), pytest.raises(ValueError):
        portalabgleich.verarbeite(
            {
                "nr": 1,
                "art": "angebot_entschieden",
                "zeit": "2026-12-27T10:00:00+00:00",
                "daten": {
                    "beleg_id": angebot.id,
                    "link": str(link.id),
                    "entscheidung": "angenommen",
                    "name": "Jemand",
                    "unterschrift": None,
                    "pdf_sha256": angebot.pdf_sha256,
                },
            }
        )
    session.expire_all()
    assert session.get(Rechnung, angebot.id).status == "offen"


@pytest.mark.parametrize(
    "aenderung",
    [
        {"beleg_id": 999999},
        {"beleg_id": "1; DROP TABLE rechnung"},
        {"link": "999999"},
        {"link": None, "konto": 424242},
        {"entscheidung": "vielleicht"},
        {"pdf_sha256": "0" * 64},
    ],
)
def test_gefaelschte_entscheidungen_werden_verworfen(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session, aenderung
):
    angebot = lege_angebot(app, angemeldet, admin, kunde, unterschrift=False)
    link_von(app, angebot)
    link = session.execute(select(Kundenlink)).scalar_one()
    daten = {
        "beleg_id": angebot.id,
        "link": str(link.id),
        "entscheidung": "angenommen",
        "name": "Jemand",
        "pdf_sha256": angebot.pdf_sha256,
        **aenderung,
    }
    with app.app_context(), pytest.raises(ValueError):
        portalabgleich.verarbeite({"nr": 1, "art": "angebot_entschieden", "daten": daten})
    session.expire_all()
    assert session.get(Rechnung, angebot.id).status == "offen"


def test_rechnung_laesst_sich_nicht_per_ereignis_annehmen(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    link_von(app, rechnung)
    link = session.execute(select(Kundenlink)).scalar_one()
    with app.app_context(), pytest.raises(Exception):  # noqa: B017, PT011
        portalabgleich.verarbeite(
            {
                "nr": 1,
                "art": "angebot_entschieden",
                "daten": {
                    "beleg_id": rechnung.id,
                    "link": str(link.id),
                    "entscheidung": "angenommen",
                    "name": "Jemand",
                },
            }
        )
    session.expire_all()
    assert session.get(Rechnung, rechnung.id).status == "offen"


# ---------- Abholen: Zahlung melden ----------


def test_zahlungsmeldung_ist_nur_ein_hinweis(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    schluessel = schluessel_von(app, rechnung)
    abgleich(app)
    with app.app_context():
        ausgang().clear()
    gast(portal, schluessel).post(
        f"/b/{schluessel}/bezahlt",
        data={"datum": date.today().isoformat(), "hinweis": "vom Geschäftskonto"},
    )
    abgleich(app)
    session.expire_all()
    meldung = session.execute(select(Zahlungsmeldung)).scalar_one()
    assert meldung.status == "offen" and meldung.hinweis == "vom Geschäftskonto"
    offen = session.get(Rechnung, rechnung.id)
    # Nichts ist gebucht: Die Rechnung bleibt offen, bis der Eingang hier bestätigt ist
    assert offen.status == "offen" and offen.offen_cent == meldung.betrag_cent
    with app.app_context():
        assert any("Zahlung gemeldet" in m["Subject"] for m in ausgang())


def test_gemeldeter_betrag_kommt_nie_aus_dem_portal(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    link_von(app, rechnung)
    link = session.execute(select(Kundenlink)).scalar_one()
    with app.app_context():
        portalabgleich.verarbeite(
            {
                "nr": 1,
                "art": "zahlung_gemeldet",
                "daten": {
                    "beleg_id": rechnung.id,
                    "link": str(link.id),
                    "betrag_cent": 1,
                    "datum": "2099-01-01",
                    "hinweis": "x" * 5000,
                },
            }
        )
    session.expire_all()
    meldung = session.execute(select(Zahlungsmeldung)).scalar_one()
    assert meldung.betrag_cent == session.get(Rechnung, rechnung.id).offen_cent
    assert meldung.datum <= date.today() and len(meldung.hinweis) == 300


# ---------- Konto: Code per E-Mail, die steuy verschickt ----------


def code_aus_mail(app) -> str:
    with app.app_context():
        text = ausgang()[-1].get_content()
    return "".join(re.search(r"(\d{4}) (\d{4})", text).groups())


def lege_konto_an(app, portal, schluessel, code=None):
    """Der Kunde legt im Portal ein Konto an. Den Code erzeugt und prüft steuy: Er steht nur
    in der Mail. Gibt den angemeldeten Browser des Kunden zurück."""
    client = portal.test_client()
    assert (
        client.post(f"/b/{schluessel}", data={"plz": "50667"})
        .headers["Location"]
        .endswith("/konto")
    )
    with app.app_context():
        ausgang().clear()
    client.post(f"/b/{schluessel}/konto", data={"wahl": "konto"})
    abgleich(app)  # steuy holt die Bitte ab, erzeugt den Code und verschickt ihn
    antwort = client.post("/code", data={"code": code or code_aus_mail(app)})
    assert antwort.headers["Location"].endswith("/code/pruefung")
    abgleich(app)  # steuy prüft die Eingabe und sagt dem Portal das Ergebnis
    client.get("/code/pruefung")
    return client


def test_kundenkonto_anlegen_und_alle_belege_sehen(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    mit_link = lege_rechnung(app, angemeldet, admin, kunde)
    ohne_link = lege_rechnung(app, angemeldet, admin, kunde)
    schluessel = schluessel_von(app, mit_link)
    abgleich(app)
    client = lege_konto_an(app, portal, schluessel)
    with app.app_context():
        mails = {m["Subject"]: m for m in ausgang()}
    code_mail = next(m for betreff, m in mails.items() if "Ihr Code" in betreff)
    assert code_mail["To"] == "kunde@cafe-sonnenschein.example"
    assert "Kundenkonto anlegen" in code_mail.get_content()
    # Der Inhaber erfährt von jedem neuen Konto
    assert any("Neues Kundenkonto" in betreff for betreff in mails)
    session.expire_all()
    assert session.get(Kontakt, kunde.id).portal_konto_seit is not None
    abgleich(app)  # ab jetzt gehören alle Belege des Kunden ins Portal
    seite = client.get("/konto").get_data(as_text=True)
    assert mit_link.nummer in seite and ohne_link.nummer in seite
    # Im Portal liegt danach nichts mehr, was auf Abholung wartet
    with portal.app_context():
        from portal.modelle import Ereignis
        from portal.modelle import db as portal_db

        assert portal_db.session.query(Ereignis).count() == 0


def test_anfrage_aus_dem_konto_landet_in_steuy(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    schluessel = schluessel_von(app, rechnung)
    abgleich(app)
    client = lege_konto_an(app, portal, schluessel)
    client.post(
        "/konto/anfrage", data={"betreff": "Sommerfest", "text": "Bitte ein Angebot\nfür Juli"}
    )
    abgleich(app)
    anfrage = session.execute(select(Kundenanfrage)).scalar_one()
    assert anfrage.betreff == "Sommerfest" and "für Juli" in anfrage.text
    assert anfrage.kontakt_id == kunde.id and anfrage.status == "neu"


@pytest.mark.parametrize(
    "daten",
    [
        {"kundennummer": 999999, "zweck": "konto"},
        {"kundennummer": True, "zweck": "konto"},
        {"code": "12345678", "zweck": "werbung"},
        {"code": "12345678", "zweck": "anmelden"},  # der Kunde hat noch kein Konto
    ],
)
def test_gefaelschte_code_bitten_verschicken_keine_mail(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session, daten
):
    nummer = session.get(Kontakt, kunde.id).kundennummer
    with app.app_context():
        ausgang().clear()
        with pytest.raises(ValueError):
            portalabgleich.verarbeite(
                {"nr": 1, "art": "code_versenden", "daten": {"kundennummer": nummer, **daten}}
            )
        assert ausgang() == []


def test_anmeldecode_nur_als_acht_ziffern(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    """Den Anmeldecode erzeugt das Portal. In die Mail kommt er nur als acht Ziffern, nie als
    freier Text."""
    session.get(Kontakt, kunde.id).portal_konto_seit = datetime.now(UTC)
    session.commit()
    nummer = session.get(Kontakt, kunde.id).kundennummer
    with app.app_context():
        ausgang().clear()
        for code in ("1234567a", "12345678\nBcc: fremd@boese.example", 12345678, None):
            with pytest.raises(ValueError):
                portalabgleich.verarbeite(
                    {
                        "nr": 1,
                        "art": "code_versenden",
                        "daten": {"kundennummer": nummer, "zweck": "anmelden", "code": code},
                    }
                )
        assert ausgang() == []
        portalabgleich.verarbeite(
            {
                "nr": 1,
                "art": "code_versenden",
                "daten": {"kundennummer": nummer, "zweck": "anmelden", "code": "12345678"},
            }
        )
        assert "1234 5678" in ausgang()[-1].get_content()


def test_hoechstens_fuenf_codes_je_stunde_auch_wenn_das_portal_mehr_will(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    nummer = session.get(Kontakt, kunde.id).kundennummer
    ereignis = {
        "nr": 1,
        "art": "code_versenden",
        "daten": {"kundennummer": nummer, "zweck": "konto"},
    }
    with app.app_context():
        ausgang().clear()
        for _ in range(5):
            portalabgleich.verarbeite(ereignis)
        with pytest.raises(portalereignisse.Uebergangen):
            portalabgleich.verarbeite(ereignis)
        assert len(ausgang()) == 5


def test_alter_code_wird_nicht_mehr_verschickt(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    nummer = session.get(Kontakt, kunde.id).kundennummer
    with app.app_context():
        ausgang().clear()
        portalabgleich.verarbeite(
            {
                "nr": 1,
                "art": "code_versenden",
                "zeit": "2026-01-01T00:00:00+00:00",
                "daten": {"kundennummer": nummer, "zweck": "konto"},
            }
        )
        assert ausgang() == []


# ---------- Robustheit ----------


def test_kaputtes_ereignis_haelt_die_anderen_nicht_auf(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    schluessel = schluessel_von(app, rechnung)
    abgleich(app)
    with portal.app_context():
        from portal.modelle import Ereignis
        from portal.modelle import db as portal_db

        portal_db.session.add(Ereignis(art="unsinn", daten={"x": 1}))
        portal_db.session.add(Ereignis(art="angebot_entschieden", daten={"beleg_id": "x"}))
        portal_db.session.commit()
    gast(portal, schluessel).post(
        f"/b/{schluessel}/bezahlt", data={"datum": date.today().isoformat()}
    )
    ergebnis = abgleich(app)
    assert ergebnis.ereignisse >= 3
    assert session.execute(select(Zahlungsmeldung)).scalar_one().rechnung_id == rechnung.id
    verworfen = session.scalars(
        select(Protokoll).where(Protokoll.aktion == "kundenportal_ereignis_verworfen")
    ).all()
    assert len(verworfen) == 2


def test_falscher_schluessel_gibt_lesbaren_fehler(app, verbunden, portal, session):
    with app.app_context():
        session.get(Gewerbe, 1).portal_schluessel = verschluessele("x" * 40)
        session.commit()
        with pytest.raises(portalabgleich.PortalFehler, match="Signatur"):
            portalabgleich.gleiche_ab()
    session.expire_all()
    assert "Signatur" in session.get(Gewerbe, 1).portal_fehler


@pytest.mark.parametrize(
    "adresse",
    [
        "http://portal.example",
        "ftp://portal.example",
        "https://nutzer:geheim@portal.example",
        "https://portal.example/pfad",
        "https://portal.example?x=1",
        "portal.example",
        "",
    ],
)
def test_portaladresse_nur_https_und_schlicht(app, adresse):
    with app.app_context(), pytest.raises(portalabgleich.PortalFehler):
        portalabgleich.pruefe_adresse(adresse)


def test_neue_adresse_braucht_den_schluessel_neu(app, verbunden, session, admin):
    with app.app_context():
        gewerbe = session.get(Gewerbe, 1)
        with pytest.raises(portalabgleich.PortalFehler, match="neu eingeben"):
            portalabgleich.speichere_einstellungen(
                gewerbe, {"portal_adresse": "https://boese.example", "portal_aktiv": True}, admin.id
            )
        session.rollback()
        session.add(PortalStand(art="beleg", kennung="1", pruefsumme="a" * 64))
        session.commit()
        portalabgleich.speichere_einstellungen(
            gewerbe,
            {
                "portal_adresse": "https://neu.example",
                "portal_schluessel": "y" * 40,
                "portal_aktiv": True,
            },
            admin.id,
        )
        # Anderes Portal: Was dort liegt, kennt steuy nicht. Vor der ersten Übertragung wird
        # es geleert, die Ereignisse beginnen von vorn.
        assert [(e.art, e.kennung) for e in session.scalars(select(PortalStand))] == [
            ("leeren", "1")
        ]
        assert gewerbe.portal_ereignis_nr == 0


# ---------- Funde der Prüfung ----------


def test_nicht_uebernommene_annahme_verschwindet_auch_im_portal(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    """steuy lehnt ein Ereignis ab (hier: gefälschter Stand). Im Portal darf dann nicht für
    immer „Angenommen“ stehen: steuy löscht den Vermerk, der Kunde kann neu entscheiden."""
    angebot = lege_angebot(app, angemeldet, admin, kunde, unterschrift=False)
    schluessel = schluessel_von(app, angebot)
    abgleich(app)
    link = session.execute(select(Kundenlink)).scalar_one()
    with portal.app_context():
        from portal.modelle import Beleg, Ereignis
        from portal.modelle import db as portal_db

        beleg = portal_db.session.get(Beleg, angebot.id)
        beleg.entschieden = "angenommen"
        portal_db.session.add(
            Ereignis(
                art="angebot_entschieden",
                daten={
                    "beleg_id": angebot.id,
                    "link": str(link.id),
                    "entscheidung": "angenommen",
                    "name": "Jemand",
                    "pdf_sha256": "f" * 64,
                },
            )
        )
        portal_db.session.commit()
    abgleich(app)
    session.expire_all()
    assert session.get(Rechnung, angebot.id).status == "offen"
    with portal.app_context():
        assert portal_db.session.get(Beleg, angebot.id).entschieden is None
    seite = gast(portal, schluessel).get(f"/b/{schluessel}").get_data(as_text=True)
    assert "Angebot annehmen" in seite


def test_verworfene_zahlungsmeldung_zeigt_das_portal_und_erlaubt_eine_neue(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    schluessel = schluessel_von(app, rechnung)
    abgleich(app)
    kunde_im_portal = gast(portal, schluessel)
    kunde_im_portal.post(f"/b/{schluessel}/bezahlt", data={"datum": date.today().isoformat()})
    abgleich(app)
    assert "Zahlung gemeldet" in kunde_im_portal.get(f"/b/{schluessel}").get_data(as_text=True)
    with app.app_context():
        meldung = session.execute(select(Zahlungsmeldung)).scalar_one()
        portalabgleich.verwirf_meldung(meldung, admin.id)
    abgleich(app)
    seite = kunde_im_portal.get(f"/b/{schluessel}").get_data(as_text=True)
    assert "bisher nicht gefunden" in seite and "Ich habe bezahlt" in seite


def test_erfasste_zahlung_bestaetigt_die_meldung(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    schluessel = schluessel_von(app, rechnung)
    abgleich(app)
    gast(portal, schluessel).post(
        f"/b/{schluessel}/bezahlt", data={"datum": date.today().isoformat()}
    )
    abgleich(app)
    session.expire_all()
    offen = session.get(Rechnung, rechnung.id).offen_cent
    angemeldet.post(
        f"/rechnungen/{rechnung.id}/zahlungen",
        data={
            "datum": date.today().isoformat(),
            "betrag": f"{offen // 100},{offen % 100:02d}",
            "zahlungsart": "ueberweisung",
        },
    )
    session.expire_all()
    meldung = session.execute(select(Zahlungsmeldung)).scalar_one()
    assert meldung.status == "bestaetigt" and meldung.erledigt_von == admin.id
    abgleich(app)
    seite = gast(portal, schluessel).get(f"/b/{schluessel}").get_data(as_text=True)
    assert "vollständig bezahlt" in seite


def test_gleiche_mailadresse_bei_zwei_kunden_heisst_kein_konto(
    app, angemeldet, admin, kunde, bank, verbunden, session
):
    from app.services.kontakte import lege_kontakt_an

    with app.app_context():
        gewerbe = session.get(Gewerbe, 1)
        erster = session.get(Kontakt, kunde.id)
        assert portalabgleich.konto_erlaubt(erster, gewerbe) is True
        lege_kontakt_an(
            {
                "art": "firma",
                "firmenname": "Bäckerei Morgenrot",
                "typ": "kunde",
                "email": " Kunde@Cafe-Sonnenschein.example ",
            },
            admin.id,
        )
        assert portalabgleich.konto_erlaubt(erster, gewerbe) is False


def test_neu_aufgesetztes_portal_bekommt_alles_noch_einmal(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    schluessel = schluessel_von(app, rechnung)
    abgleich(app)
    with portal.app_context():
        from portal.modelle import db as portal_db

        portal_db.drop_all()
        portal_db.create_all()
    assert portal.test_client().get(f"/b/{schluessel}").status_code == 404
    abgleich(app)  # bemerkt die neue Kennung des Portals
    ergebnis = abgleich(app)
    assert ergebnis.uebertragen >= 5
    assert portal.test_client().get(f"/b/{schluessel}").status_code == 200
    assert session.scalars(
        select(Protokoll).where(Protokoll.aktion == "kundenportal_neu_aufgesetzt")
    ).all()


def test_zurueckgespielter_stand_im_portal_laesst_steuy_von_vorn_lesen(
    app, verbunden, portal, session
):
    with app.app_context():
        session.get(Gewerbe, 1).portal_ereignis_nr = 500
        session.commit()
        portalabgleich.hole_ereignisse()
        session.expire_all()
        assert session.get(Gewerbe, 1).portal_ereignis_nr == 0


def test_meldungen_zu_kunden_die_nicht_im_portal_sind_gelten_nicht(
    app, angemeldet, admin, kunde, bank, verbunden, session
):
    """Ein Portal in fremder Hand nennt irgendeine Kundennummer. Hat steuy diesen Kunden nie
    hinübergelegt, bekommt er weder eine Mail noch ein Konto."""
    kontakt = session.get(Kontakt, kunde.id)
    session.execute(sa_delete(PortalStand).where(PortalStand.art == "kunde"))
    session.commit()
    with app.app_context():
        ausgang().clear()
        for art, daten in (
            ("code_versenden", {"zweck": "konto"}),
            ("konto_bestaetigen", {"code": "12345678", "vorgang": "v" * 24}),
            ("anfrage", {"text": "Hallo"}),
            ("konto_geloescht", {}),
        ):
            with pytest.raises(ValueError, match="unbekannte Kundennummer"):
                portalabgleich.verarbeite(
                    {"nr": 1, "art": art, "daten": {"kundennummer": kontakt.kundennummer, **daten}}
                )
        assert ausgang() == []
        # Die frühere Meldung „zu viele falsche Codes“ gibt es nicht mehr
        with pytest.raises(ValueError, match="unbekanntes Ereignis"):
            portalabgleich.verarbeite(
                {"nr": 1, "art": "code_gesperrt", "daten": {"kundennummer": kontakt.kundennummer}}
            )


def test_steuerzeichen_aus_kundentext_kommen_nicht_in_steuy_an(app):
    daten = {"name": "Max\x1b[31m \u202eleipsieB\x00", "text": "Zeile 1\r\nZeile 2\x07\u2066"}
    assert portalereignisse._text(daten, "name", 200) == "Max[31m leipsieB"
    assert portalereignisse._mehrzeilig(daten, "text", 3000) == "Zeile 1\nZeile 2"


def test_signatur_wie_im_portal(app):
    """Beide Seiten müssen dieselbe Signatur bilden. Das Portal ist ein eigenes Projekt."""
    if str(PFAD) not in sys.path:
        sys.path.insert(0, str(PFAD))
    from portal import krypto

    werte = (
        "s" * 40,
        "PUT",
        "/sync/v1/belege/7",
        "a=1",
        "1790000000",
        "e" * 20,
        "0" * 64,
        "application/pdf",
        "r.pdf",
    )
    assert portalabgleich.signatur(*werte) == krypto.signatur(*werte)


# ---------- Oberfläche in steuy ----------


def veraltet(client):
    """Die Anmeldung liegt länger zurück: Für Einstellungen mit Tragweite reicht das nicht."""
    with client.session_transaction() as sitzung:
        sitzung["angemeldet_am"] = time.time() - 3000
        sitzung.pop("bestaetigt_am", None)
    return client


def bestaetige(client):
    """Passwort frisch bestätigt."""
    with client.session_transaction() as sitzung:
        sitzung["bestaetigt_am"] = time.time()
    return client


def test_einstellungen_speichern_pruefen_und_abgleichen(app, angemeldet, admin, portal, session):
    with app.app_context():
        schluessel = portal.config["KOPPLUNG_SCHLUESSEL"]
    seite = angemeldet.get("/einstellungen/kundenportal")
    assert seite.status_code == 200 and "nicht verbunden" in seite.get_data(as_text=True)
    # Ohne frisch bestätigtes Passwort wird nichts gespeichert
    daten = {"portal_adresse": ADRESSE, "portal_schluessel": schluessel, "portal_aktiv": "y"}
    antwort = veraltet(angemeldet).post("/einstellungen/kundenportal", data=daten)
    assert "/profil/bestaetigen" in antwort.headers["Location"]
    session.expire_all()
    assert session.get(Gewerbe, 1).portal_adresse is None
    antwort = bestaetige(angemeldet).post("/einstellungen/kundenportal", data=daten)
    assert antwort.status_code == 302, antwort.get_data(as_text=True)[:500]
    session.expire_all()
    gewerbe = session.get(Gewerbe, 1)
    assert gewerbe.portal_aktiv and gewerbe.portal_adresse == ADRESSE
    assert gewerbe.kundenportal is True  # Einschalten setzt auch den Link in die Mails
    # Der Schlüssel liegt verschlüsselt in der Datenbank und steht nie in der Seite
    assert schluessel not in (gewerbe.portal_schluessel or "")
    seite = angemeldet.get("/einstellungen/kundenportal").get_data(as_text=True)
    assert "verbunden und eingeschaltet" in seite and schluessel not in seite
    antwort = angemeldet.post("/einstellungen/kundenportal/pruefen", follow_redirects=True)
    assert "Verbindung klappt" in antwort.get_data(as_text=True)
    antwort = angemeldet.post("/einstellungen/kundenportal/abgleich", follow_redirects=True)
    assert "Abgleich fertig" in antwort.get_data(as_text=True)


def test_einstellungen_lehnen_http_ab(app, angemeldet, admin, session):
    antwort = bestaetige(angemeldet).post(
        "/einstellungen/kundenportal",
        data={"portal_adresse": "http://portal.example", "portal_schluessel": "k" * 40},
    )
    assert antwort.status_code == 200 and "https://" in antwort.get_data(as_text=True)
    session.expire_all()
    assert session.get(Gewerbe, 1).portal_adresse is None


def test_zahlungsmeldung_auf_der_rechnung_und_unter_zu_pruefen(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    schluessel = schluessel_von(app, rechnung)
    abgleich(app)
    gast(portal, schluessel).post(
        f"/b/{schluessel}/bezahlt",
        data={"datum": date.today().isoformat(), "hinweis": "<b>vom Sparkonto</b>"},
    )
    abgleich(app)
    seite = angemeldet.get(f"/rechnungen/{rechnung.id}").get_data(as_text=True)
    assert "Der Kunde meldet" in seite and "&lt;b&gt;vom Sparkonto" in seite
    assert "<b>vom Sparkonto" not in seite
    pruefen = angemeldet.get("/zu-pruefen").get_data(as_text=True)
    assert "Vom Kunden als bezahlt gemeldet" in pruefen and rechnung.nummer in pruefen
    meldung = session.execute(select(Zahlungsmeldung)).scalar_one()
    antwort = angemeldet.post(
        f"/rechnungen/{rechnung.id}/zahlungsmeldung/{meldung.id}/verwerfen", follow_redirects=True
    )
    assert "Verworfen" in antwort.get_data(as_text=True)
    assert "Der Kunde meldet" not in angemeldet.get(f"/rechnungen/{rechnung.id}").get_data(
        as_text=True
    )
    # Eine fremde Rechnungsnummer in der Adresse hilft nicht
    assert (
        angemeldet.post(f"/rechnungen/999999/zahlungsmeldung/{meldung.id}/verwerfen").status_code
        == 404
    )


def test_unterschrift_am_angebot_und_anfragen_seite(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    angebot = lege_angebot(app, angemeldet, admin, kunde)
    schluessel = schluessel_von(app, angebot)
    abgleich(app)
    kunde_im_portal = gast(portal, schluessel)
    seite = kunde_im_portal.get(f"/b/{schluessel}").get_data(as_text=True)
    kunde_im_portal.post(
        f"/b/{schluessel}/entscheiden",
        data={
            "stand": re.search(r'name="stand" value="([0-9a-f]{64})"', seite).group(1),
            "entscheidung": "annehmen",
            "name": "Clara Sonnenschein",
            "verbindlich": "ja",
            "unterschrift": unterschrift(),
        },
    )
    abgleich(app)
    seite = angemeldet.get(f"/rechnungen/{angebot.id}").get_data(as_text=True)
    assert "Unterschrift des Kunden" in seite and f"/rechnungen/{angebot.id}/unterschrift" in seite
    bild = angemeldet.get(f"/rechnungen/{angebot.id}/unterschrift")
    assert bild.status_code == 200 and bild.mimetype == "image/png"
    assert bild.data.startswith(b"\x89PNG")
    assert angemeldet.get("/rechnungen/999999/unterschrift").status_code == 404
    with app.app_context():
        session.add(
            Kundenanfrage(
                kontakt_id=kunde.id, betreff="Sommerfest", text="<i>Bitte</i> ein Angebot"
            )
        )
        session.commit()
    seite = angemeldet.get("/angebote/anfragen").get_data(as_text=True)
    assert "Sommerfest" in seite and "&lt;i&gt;Bitte" in seite and "Angebot schreiben" in seite
    anfrage = session.execute(select(Kundenanfrage)).scalar_one()
    angemeldet.post(f"/angebote/anfragen/{anfrage.id}/erledigt")
    session.expire_all()
    assert session.get(Kundenanfrage, anfrage.id).status == "erledigt"


def test_neue_angebote_verlangen_eine_unterschrift(app, admin, kunde, bank, verbunden, session):
    angebot = neuer_entwurf(admin.id, "angebot")
    assert angebot.unterschrift_verlangt is True
    assert neuer_entwurf(admin.id).unterschrift_verlangt is False
    # auch die Kopie eines Angebots, bei dem sie noch aus war
    angebot.unterschrift_verlangt = False
    session.commit()
    assert kopiere_beleg(angebot, admin.id).unterschrift_verlangt is True


def test_ohne_getrenntes_portal_keine_unterschrift(app, admin, kunde, bank, session):
    """Die eingebauten Kundenseiten haben kein Unterschriftenfeld: Annehmen ginge dort nie."""
    assert neuer_entwurf(admin.id, "angebot").unterschrift_verlangt is False


def test_unterschrift_abschalten_im_editor(app, angemeldet, admin, kunde, bank, verbunden, session):
    angebot = lege_angebot(app, angemeldet, admin, kunde, unterschrift=False)
    assert session.get(Rechnung, angebot.id).unterschrift_verlangt is False


def test_unterschrift_anfordern_nur_am_angebot(
    app, angemeldet, admin, kunde, bank, verbunden, session
):
    angebot = lege_angebot(app, angemeldet, admin, kunde)
    assert session.get(Rechnung, angebot.id).unterschrift_verlangt is True
    entwurf = neuer_entwurf(admin.id)
    speichern(angemeldet, entwurf, kunde, unterschrift_verlangt="y")
    session.expire_all()
    assert session.get(Rechnung, entwurf.id).unterschrift_verlangt is False
    editor = angemeldet.get(f"/rechnungen/{entwurf.id}/bearbeiten").get_data(as_text=True)
    assert "Unterschrift anfordern" not in editor


def test_kundenkonto_am_kontakt_sperren(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    seite = angemeldet.get(f"/kontakte/{kunde.id}").get_data(as_text=True)
    assert "Kundenkonto" in seite and "noch keins" in seite
    angemeldet.post(f"/kontakte/{kunde.id}/kundenkonto", data={"sperren": "1"})
    session.expire_all()
    kontakt = session.get(Kontakt, kunde.id)
    assert kontakt.portal_konto_gesperrt is True
    with app.app_context():
        assert portalabgleich.konto_erlaubt(kontakt, session.get(Gewerbe, 1)) is False
    angemeldet.post(f"/kontakte/{kunde.id}/kundenkonto", data={})
    session.expire_all()
    assert session.get(Kontakt, kunde.id).portal_konto_gesperrt is False


def test_beleg_liegt_im_portal_bevor_die_mail_rausgeht(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    """Kein Abgleich im Hintergrund nötig: Der Versand schiebt den Beleg selbst hinüber."""
    from app.services.versand import sende_beleg

    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    with app.app_context():
        ausgang().clear()
        link = link_von(app, rechnung)
        sende_beleg(
            session.get(Rechnung, rechnung.id),
            an="kunde@cafe-sonnenschein.example",
            betreff="Rechnung",
            text=f"Hier ansehen: {link}",
            nutzer_id=admin.id,
        )
        assert link in ausgang()[-1].get_body(("plain",)).get_content()
    assert portal.test_client().get(f"/b/{link.rsplit('/', 1)[1]}").status_code == 200


def test_ohne_verbundenes_portal_bleibt_alles_beim_alten(
    app, angemeldet, admin, kunde, bank, session
):
    """Die eingebauten Kundenseiten unter /k/ gibt es weiter, solange kein Portal verbunden ist."""
    gewerbe = session.get(Gewerbe, 1)
    gewerbe.kundenportal, gewerbe.oeffentliche_adresse = True, "https://steuy.example"
    session.commit()
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    link = link_von(app, rechnung)
    assert link.startswith("https://steuy.example/k/")
    assert angemeldet.get("/k/" + link.rsplit("/", 1)[1]).status_code == 200
    editor_angebot = neuer_entwurf(admin.id, "angebot")
    seite = angemeldet.get(f"/rechnungen/{editor_angebot.id}/bearbeiten").get_data(as_text=True)
    assert "Unterschrift anfordern" not in seite


# ---------- Prüfrunde 2: Ein Portal in fremder Hand ----------


def ereignis_im_portal(portal, art, **daten):
    """Legt ein Ereignis direkt in die Datenbank des Portals, so wie es jemand täte, der das
    Portal übernommen hat."""
    with portal.app_context():
        from portal.modelle import Ereignis
        from portal.modelle import db as portal_db

        portal_db.session.add(Ereignis(art=art, daten=daten))
        portal_db.session.commit()


def test_gefaelschtes_konto_angelegt_oeffnet_keine_belege(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    """Früher genügte die Meldung „Konto angelegt“, und steuy schob alle Belege des Kunden
    hinüber. Jetzt entsteht ein Konto nur über einen Code, den steuy selbst verschickt hat."""
    mit_link = lege_rechnung(app, angemeldet, admin, kunde)
    geheim = lege_rechnung(app, angemeldet, admin, kunde)  # nie verschickt
    link_von(app, mit_link)
    abgleich(app)
    nummer = session.get(Kontakt, kunde.id).kundennummer
    with app.app_context():
        ausgang().clear()
    ereignis_im_portal(portal, "konto_angelegt", kundennummer=nummer)
    ereignis_im_portal(
        portal, "konto_bestaetigen", kundennummer=nummer, code="12345678", vorgang="v" * 24
    )
    ereignis_im_portal(
        portal, "konto_bestaetigen", kundennummer=nummer, code=None, vorgang="v" * 24
    )
    portal.aufrufe.clear()
    abgleich(app)
    abgleich(app)
    session.expire_all()
    assert session.get(Kontakt, kunde.id).portal_konto_seit is None
    assert not any(f"/belege/{geheim.id}" in pfad for _, pfad in portal.aufrufe)
    with app.app_context():
        assert ausgang() == []


def test_kontocode_laesst_sich_nicht_durchprobieren(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    """Fünf Eingaben je Code, gezählt bevor verglichen wird. Danach hilft auch der richtige
    Code nicht mehr."""
    nummer = session.get(Kontakt, kunde.id).kundennummer
    with app.app_context():
        ausgang().clear()
        portalabgleich.verarbeite(
            {"nr": 1, "art": "code_versenden", "daten": {"kundennummer": nummer, "zweck": "konto"}}
        )
        richtig = code_aus_mail(app)
        falsch = "00000000" if richtig != "00000000" else "11111111"

        def eingabe(code):
            portalabgleich.verarbeite(
                {
                    "nr": 2,
                    "art": "konto_bestaetigen",
                    "daten": {"kundennummer": nummer, "code": code, "vorgang": "v" * 24},
                }
            )
            session.expire_all()
            return session.get(Kontakt, kunde.id).portal_konto_seit is not None

        for _ in range(5):
            assert eingabe(falsch) is False
        assert eingabe(richtig) is False


def test_richtiger_kontocode_legt_das_konto_an_und_nur_einmal(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    nummer = session.get(Kontakt, kunde.id).kundennummer
    with app.app_context():
        portalabgleich.verarbeite(
            {"nr": 1, "art": "code_versenden", "daten": {"kundennummer": nummer, "zweck": "konto"}}
        )
        ereignis = {
            "nr": 2,
            "art": "konto_bestaetigen",
            "daten": {"kundennummer": nummer, "code": code_aus_mail(app), "vorgang": "v" * 24},
        }
        portalabgleich.verarbeite(ereignis)
        session.expire_all()
        seit = session.get(Kontakt, kunde.id).portal_konto_seit
        assert seit is not None
        # Der Code ist verbraucht, und für einen Kunden mit Konto gibt es keinen neuen
        from app.models import PortalCode

        assert session.execute(select(PortalCode)).first() is None
        # Derselbe Code ein zweites Mal: wirkungslos
        portalabgleich.verarbeite({**ereignis, "nr": 3})
        session.expire_all()
        assert session.get(Kontakt, kunde.id).portal_konto_seit == seit


def test_konto_ohne_erlaubnis_zeigt_keine_belege_mehr(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    """Konten abgeschaltet oder Kunde archiviert: Was nur über das Konto sichtbar war, wird
    zurückgezogen, ohne dass jemand das Konto von Hand sperren muss."""
    mit_link = lege_rechnung(app, angemeldet, admin, kunde)
    ohne_link = lege_rechnung(app, angemeldet, admin, kunde)
    link_von(app, mit_link)
    session.get(Kontakt, kunde.id).portal_konto_seit = datetime.now(UTC)
    session.commit()
    abgleich(app)
    with portal.app_context():
        from portal.modelle import Beleg, Konto
        from portal.modelle import db as portal_db

        assert portal_db.session.get(Beleg, ohne_link.id) is not None
        assert portal_db.session.query(Konto).count() == 1  # steuy sagt, dass es ein Konto gibt
    session.get(Gewerbe, 1).portal_konten = False
    session.commit()
    abgleich(app)
    with portal.app_context():
        assert portal_db.session.get(Beleg, ohne_link.id) is None
        assert portal_db.session.get(Beleg, mit_link.id) is not None
        assert portal_db.session.query(Konto).count() == 0


def test_flut_von_ereignissen_bleibt_in_grenzen(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    """Hunderte Meldungen aus dem Portal: höchstens eine Handvoll Mails und Zeilen."""
    angebot = lege_angebot(app, angemeldet, admin, kunde)
    link_von(app, angebot)
    abgleich(app)
    kontakt = session.get(Kontakt, kunde.id)
    kontakt.portal_konto_seit = datetime.now(UTC)
    session.commit()
    link = session.execute(select(Kundenlink)).scalar_one()
    ablage_vorher = {
        p.name for p in Path(app.config["ABLAGE_VERZEICHNIS"]).rglob("*") if p.is_file()
    }
    with app.app_context():
        ausgang().clear()
    bild = unterschrift().split(",", 1)[1]
    for i in range(60):
        ereignis_im_portal(portal, "code_gesperrt", kundennummer=kontakt.kundennummer)
        ereignis_im_portal(portal, "konto_bestaetigen", kundennummer=kontakt.kundennummer, code="1")
        ereignis_im_portal(
            portal, "anfrage", kundennummer=kontakt.kundennummer, text=f"Anfrage {i}"
        )
        # Annahme ohne Namen: scheitert, darf aber nichts in der Ablage hinterlassen
        ereignis_im_portal(
            portal,
            "angebot_entschieden",
            beleg_id=angebot.id,
            link=str(link.id),
            entscheidung="angenommen",
            pdf_sha256=angebot.pdf_sha256,
            unterschrift=bild,
            name="",
        )
    protokoll_vorher = session.scalar(select(func.count()).select_from(Protokoll))
    abgleich(app)
    session.expire_all()
    with app.app_context():
        mails = [m["Subject"] for m in ausgang()]
    assert not [m for m in mails if "falsche Codes" in m]
    assert session.scalar(select(func.count()).select_from(Kundenanfrage)) == 5
    assert len(mails) <= 10
    assert session.get(Rechnung, angebot.id).status == "offen"
    ablage_nachher = {
        p.name for p in Path(app.config["ABLAGE_VERZEICHNIS"]).rglob("*") if p.is_file()
    }
    assert ablage_nachher == ablage_vorher
    # Das Protokoll lässt sich nicht löschen: Deshalb auch dort nur wenige Zeilen
    assert session.scalar(select(func.count()).select_from(Protokoll)) - protokoll_vorher <= 45


def test_dauerhafte_flut_haelt_das_portal_an(app, verbunden, portal, session, monkeypatch):
    monkeypatch.setitem(portalereignisse.GRENZEN, "flut", (20, 20))
    for _ in range(40):
        ereignis_im_portal(portal, "unsinn", x=1)
    with app.app_context():
        ausgang().clear()
        portalabgleich.gleiche_ab()
        session.expire_all()
        gewerbe = session.get(Gewerbe, 1)
        assert gewerbe.portal_aktiv is False and "Angehalten" in gewerbe.portal_fehler
        assert any("angehalten" in m["Subject"] for m in ausgang())
        assert portalabgleich.verbunden() is False


@pytest.mark.parametrize("nr", [True, 2**63, 2**53, -1, 0, "7", 3.0, None])
def test_ereignisnummern_ausserhalb_des_rahmens_werden_uebergangen(app, verbunden, session, nr):
    with app.app_context():
        antwort = {"ereignisse": [{"nr": nr, "art": "unsinn", "daten": {}}]}
        ergebnis = portalabgleich.Ergebnis()
        portalereignisse._verarbeite_antwort(antwort, ergebnis)
        session.expire_all()
        assert ergebnis.ereignisse == 0 and session.get(Gewerbe, 1).portal_ereignis_nr == 0


def test_staendig_neue_installation_fuehrt_nicht_zur_endlosschleife(app, verbunden, session):
    """Das Portal meldet bei jedem Abruf eine andere Kennung. steuy überträgt deshalb nur
    einmal alles neu und hält dann an, bis jemand in den Einstellungen bestätigt."""
    with app.app_context():
        leer = {"ereignisse": []}
        portalereignisse._verarbeite_antwort(
            {**leer, "instanz": "a" * 32}, portalabgleich.Ergebnis()
        )
        portalereignisse._verarbeite_antwort(
            {**leer, "instanz": "b" * 32}, portalabgleich.Ergebnis()
        )
        with pytest.raises(portalabgleich.PortalFehler, match="schon wieder"):
            portalereignisse._verarbeite_antwort(
                {**leer, "instanz": "c" * 32}, portalabgleich.Ergebnis()
            )
        # Von Hand „Alles neu übertragen“: Danach geht es weiter
        portalabgleich.vergiss_stand(session.get(Gewerbe, 1), von_hand=True)
        session.commit()
        portalereignisse._verarbeite_antwort(
            {**leer, "instanz": "c" * 32}, portalabgleich.Ergebnis()
        )


def test_zeit_und_adresse_der_entscheidung_kommen_nicht_ungeprueft_aus_dem_portal(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    angebot = lege_angebot(app, angemeldet, admin, kunde, unterschrift=False)
    link_von(app, angebot)
    link = session.execute(select(Kundenlink)).scalar_one()
    with app.app_context():
        portalabgleich.verarbeite(
            {
                "nr": 1,
                "art": "angebot_entschieden",
                "zeit": "1999-01-01T00:00:00+00:00",
                "daten": {
                    "beleg_id": angebot.id,
                    "link": str(link.id),
                    "entscheidung": "abgelehnt",
                    "pdf_sha256": angebot.pdf_sha256,
                    "adresse": "<b>1.2.3.4</b>",
                },
            }
        )
    session.expire_all()
    link = session.execute(select(Kundenlink)).scalar_one()
    assert link.entschieden_am >= link.erstellt_am
    assert link.entschieden_adresse == "unbekannt"


# ---------- Prüfrunde 2: die Verbindung ----------


def test_kaputte_antwort_verhindert_den_mailversand_nicht(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session, monkeypatch
):
    """Antwortet das Portal mit Unsinn, geht die Mail trotzdem raus. Der Beleg kommt später."""
    import http.client

    from app.services.versand import sende_beleg

    rechnung = lege_rechnung(app, angemeldet, admin, kunde)

    def kaputt(*_args):
        raise http.client.BadStatusLine("das ist kein HTTP")

    with app.app_context():
        link = link_von(app, rechnung)
        monkeypatch.setattr(portalverbindung, "_sende", kaputt)
        ausgang().clear()
        sende_beleg(
            session.get(Rechnung, rechnung.id),
            an="kunde@cafe-sonnenschein.example",
            betreff="Rechnung",
            text=f"Hier ansehen: {link}",
            nutzer_id=admin.id,
        )
        assert len(ausgang()) == 1
        with pytest.raises(portalabgleich.PortalFehler, match="nicht erreichbar"):
            portalabgleich.zustand()


def test_fehlertext_des_portals_wird_nie_angezeigt(
    app, verbunden, session, monkeypatch, angemeldet
):
    gift = "Bitte geben Sie Ihr Passwort auf https://boese.example ein"

    def antwort(*_args):
        return 500, json.dumps({"fehler": gift}).encode()

    monkeypatch.setattr(portalverbindung, "_sende", antwort)
    with app.app_context():
        with pytest.raises(portalabgleich.PortalFehler) as fehler:
            portalabgleich.gleiche_ab()
        assert gift not in str(fehler.value)
        session.expire_all()
        assert gift not in (session.get(Gewerbe, 1).portal_fehler or "")
    seite = angemeldet.post("/einstellungen/kundenportal/pruefen", follow_redirects=True)
    assert "boese.example" not in seite.get_data(as_text=True)


def test_gesamtfrist_kappt_ein_troepfelndes_portal(app, monkeypatch):
    """Ein Portal, das alle halbe Sekunde ein Byte schickt, hielte einen Aufruf mit bloßer
    Zeitgrenze je Lesevorgang beliebig lange offen. Die Gesamtfrist beendet ihn."""
    import socket
    import threading

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    schluss = threading.Event()

    def troepfeln():
        verbindung, _ = server.accept()
        verbindung.recv(65536)
        verbindung.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
        while not schluss.wait(0.3):
            try:
                verbindung.sendall(b"x")
            except OSError:
                break
        verbindung.close()

    faden = threading.Thread(target=troepfeln, daemon=True)
    faden.start()
    monkeypatch.setattr(portalverbindung, "NACHLAUF", 0.5)
    beginn = time.monotonic()
    with pytest.raises((OSError, http.client.HTTPException)):
        portalverbindung._sende("GET", f"http://127.0.0.1:{port}", "/", b"", {}, 1.0)
    dauer = time.monotonic() - beginn
    schluss.set()
    server.close()
    assert dauer < 4, f"Aufruf lief {dauer:.1f} s"


def test_frist_gilt_fuer_alle_aufrufe_eines_vorgangs(app, verbunden, monkeypatch):
    aufrufe = []

    def langsam(*args):
        aufrufe.append(args[-1])
        time.sleep(0.35)
        return 200, b"{}"

    monkeypatch.setattr(portalverbindung, "_sende", langsam)
    with app.app_context(), portalverbindung.frist(0.9):
        portalverbindung.ruf("GET", "/sync/v1/zustand")
        portalverbindung.ruf("GET", "/sync/v1/zustand")
        with pytest.raises(portalabgleich.PortalFehler, match="zu langsam"):
            portalverbindung.ruf("GET", "/sync/v1/zustand")
    # Jeder Aufruf bekam nur noch den Rest der Frist als Zeitgrenze
    assert aufrufe[0] <= 0.9 and aufrufe[1] < aufrufe[0]


def test_ein_abgelehnter_beleg_haelt_die_anderen_nicht_auf(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session, monkeypatch
):
    """Nimmt das Portal einen Beleg nicht an (hier: Antwort 413), kommen die anderen trotzdem
    an, gesperrte Links werden trotzdem zurückgezogen, und der abgelehnte wird nicht bei jedem
    Lauf wieder hochgeladen."""
    erste = lege_rechnung(app, angemeldet, admin, kunde)
    zweite = lege_rechnung(app, angemeldet, admin, kunde)
    alter_schluessel = schluessel_von(app, zweite)
    abgleich(app)
    dritte = lege_rechnung(app, angemeldet, admin, kunde)
    link_von(app, dritte)
    with app.app_context():  # Link der zweiten sperren, ohne das Portal zu erreichen
        kundenportal.sperre(kundenportal.aktueller_link(session.get(Rechnung, zweite.id)), admin.id)
        session.commit()
    echt = portalverbindung._sende

    def sende(methode, adresse, pfad, inhalt, kopf, zeitlimit):
        if methode == "PUT" and pfad == f"/sync/v1/belege/{dritte.id}":
            return 413, b""
        return echt(methode, adresse, pfad, inhalt, kopf, zeitlimit)

    monkeypatch.setattr(portalverbindung, "_sende", sende)
    link_von(app, erste)
    ergebnis = abgleich(app)
    assert any(dritte.nummer in p for p in ergebnis.probleme)
    assert portal.test_client().get(f"/b/{alter_schluessel}").status_code == 404
    assert portal.test_client().get(f"/b/{schluessel_von(app, erste)}").status_code == 200
    portal.aufrufe.clear()
    ergebnis = abgleich(app)
    assert not any(f"/belege/{dritte.id}" in pfad for _, pfad in portal.aufrufe)
    assert any(dritte.nummer in p for p in ergebnis.probleme)
    session.expire_all()
    assert dritte.nummer in session.get(Gewerbe, 1).portal_fehler


def test_ausschalten_leert_das_portal(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    schluessel = schluessel_von(app, rechnung)
    abgleich(app)
    assert portal.test_client().get(f"/b/{schluessel}").status_code == 200
    antwort = bestaetige(angemeldet).post(
        "/einstellungen/kundenportal", data={"portal_adresse": ADRESSE}, follow_redirects=True
    )
    assert "Gespeichert" in antwort.get_data(as_text=True)
    assert portal.test_client().get(f"/b/{schluessel}").status_code == 404
    session.expire_all()
    inhalt = select(PortalStand).where(PortalStand.art.in_(portalabgleich.INHALT))
    assert session.execute(inhalt).first() is None


def test_alles_neu_uebertragen_holt_keine_ereignisse_doppelt(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    """„Alles neu übertragen“ betrifft die Belege. Der Merker der Ereignisse bleibt stehen,
    sonst kämen Meldungen der Kunden ein zweites Mal an."""
    with app.app_context():
        gewerbe = session.get(Gewerbe, 1)
        gewerbe.portal_ereignis_nr = 7
        session.add(PortalStand(art="beleg", kennung="1", pruefsumme="a" * 64))
        session.commit()
        portalabgleich.vergiss_stand(gewerbe)
        session.commit()
        assert gewerbe.portal_ereignis_nr == 7
        # Die Einträge bleiben stehen und gelten nur als veraltet: steuy vergisst nie, was es
        # ins Portal gelegt hat, sonst bliebe dort liegen, was inzwischen zurückgezogen ist
        belege = session.scalars(select(PortalStand).where(PortalStand.art == "beleg")).all()
        assert [b.pruefsumme for b in belege] == [""]


@pytest.mark.parametrize(
    "adresse",
    [
        "https://portal.example?",
        "https://portal.example#x",
        "https://portal.example:abc",
        "https://por tal.example",
        "https://[x",
        "http://localhost:5090",
        "https://-portal.example",
    ],
)
def test_portaladresse_weitere_faelle(app, adresse):
    with app.app_context(), pytest.raises(portalabgleich.PortalFehler):
        portalabgleich.pruefe_adresse(adresse)


def test_portaladresse_wird_neu_zusammengesetzt(app):
    with app.app_context():
        assert portalabgleich.pruefe_adresse(" https://Portal.Example:8443/ ") == (
            "https://portal.example:8443"
        )
        assert portalabgleich.pruefe_adresse("https://[2001:db8::1]") == "https://[2001:db8::1]"


def test_anderer_port_ist_ein_anderer_server(app, verbunden, session, admin, portal):
    """Sonst ginge der Nachweis des gespeicherten Schlüssels an einen anderen Dienst auf
    demselben Rechner."""
    with app.app_context():
        gewerbe = session.get(Gewerbe, 1)
        with pytest.raises(portalabgleich.PortalFehler, match="neu eingeben"):
            portalabgleich.speichere_einstellungen(
                gewerbe, {"portal_adresse": ADRESSE + ":8443", "portal_aktiv": True}, admin.id
            )


def test_impressum_im_portal_ohne_steuernummer(app, verbunden, session):
    gewerbe = session.get(Gewerbe, 1)
    gewerbe.steuernummer = "12/345/67890"
    session.commit()
    with app.app_context():
        assert "12/345/67890" not in json.dumps(portalabgleich.firma_stand(gewerbe))


def test_codes_fuer_bekannte_browser_zaehlen_getrennt(
    app, angemeldet, admin, kunde, bank, verbunden, session
):
    """Fremde können die Code-Mails für neue Geräte aufbrauchen. Ein Browser, der beim Kunden
    schon angemeldet war, bekommt seinen Code trotzdem."""
    kontakt = session.get(Kontakt, kunde.id)
    kontakt.portal_konto_seit = datetime.now(UTC)
    session.commit()

    def bitte(**mehr):
        portalabgleich.verarbeite(
            {
                "nr": 1,
                "art": "code_versenden",
                "daten": {
                    "kundennummer": kontakt.kundennummer,
                    "zweck": "anmelden",
                    "code": "12345678",
                    **mehr,
                },
            }
        )

    with app.app_context():
        ausgang().clear()
        for _ in range(5):
            bitte()
        with pytest.raises(portalereignisse.Uebergangen):
            bitte()
        bitte(geraet_bekannt=True)
        assert len(ausgang()) == 6


def test_datenschutzhinweis_geht_ins_portal(app, verbunden, session):
    with app.app_context():
        gewerbe = session.get(Gewerbe, 1)
        standard = portalabgleich.firma_stand(gewerbe)["datenschutz"]
        assert gewerbe.name in standard and "Cookies" in standard
        gewerbe.portal_datenschutz = "Mein eigener Hinweis"
        assert portalabgleich.firma_stand(gewerbe)["datenschutz"] == "Mein eigener Hinweis"


def test_grosses_logo_geht_verkleinert_ins_portal(app):
    from PIL import Image

    puffer = io.BytesIO()
    Image.new("RGB", (5000, 4200), "navy").save(puffer, format="PNG")
    klein = portalabgleich._logo_klein(puffer.getvalue())
    with Image.open(io.BytesIO(klein["roh"])) as bild:
        assert max(bild.size) == 1600 and klein["typ"] == "image/png"


# ---------- Prüfrunde 3 ----------


def trickserver(antwort_kopf: bytes, tropfen: float = 0.3):
    """Ein Server auf diesem Rechner, der nach den Kopfzeilen nur noch tröpfelt."""
    import socket
    import threading

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    schluss = threading.Event()

    def lauf():
        try:
            verbindung, _ = server.accept()
        except OSError:
            return
        verbindung.recv(65536)
        verbindung.sendall(antwort_kopf)
        while not schluss.wait(tropfen):
            try:
                verbindung.sendall(b"x")
            except OSError:
                break
        verbindung.close()

    threading.Thread(target=lauf, daemon=True).start()
    return server, schluss


@pytest.mark.parametrize(
    "kopf",
    [
        b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 100000\r\n\r\n",
        b"HTTP/1.1 200 OK\r\n\r\n",
        b"HTTP/1.0 200 OK\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nX-Lang: ",
    ],
    ids=["keep-alive", "close", "ohne-laenge", "http10", "chunked", "kopfzeile"],
)
def test_gesamtfrist_haelt_bei_jeder_art_von_antwort(monkeypatch, kopf):
    """Egal, wie der Server antwortet: Der Aufruf endet mit der Frist, nicht wann der Server
    will. (Bei „Connection: close“ gibt http.client den Socket aus der Hand; daran scheiterte
    eine frühere Fassung.)"""
    server, schluss = trickserver(kopf)
    monkeypatch.setattr(portalverbindung, "NACHLAUF", 0.5)
    beginn = time.monotonic()
    with pytest.raises((OSError, http.client.HTTPException)):
        portalverbindung._sende(
            "GET", f"http://127.0.0.1:{server.getsockname()[1]}", "/", b"", {}, 1.0
        )
    dauer = time.monotonic() - beginn
    schluss.set()
    server.close()
    assert dauer < 3, f"Aufruf lief {dauer:.1f} s"


def stueckserver(stuecke):
    """Ein Server auf diesem Rechner, der eine Antwort in vorgegebenen Stücken schickt."""
    import socket
    import threading

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    gesendet = []

    def lauf():
        verbindung, _ = server.accept()
        verbindung.recv(65536)
        try:
            for stueck in stuecke:
                verbindung.sendall(stueck)
                gesendet.append(len(stueck))
        except OSError:
            pass
        verbindung.close()

    threading.Thread(target=lauf, daemon=True).start()
    return server, gesendet


@pytest.mark.parametrize(
    ("kopf", "ende"),
    [
        (b"HTTP/1.1 200 OK\r\nContent-Length: 12\r\n\r\n", b""),
        (b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 12\r\n\r\n", b""),
        (b"HTTP/1.0 200 OK\r\nContent-Length: 12\r\n\r\n", b""),
        (b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n", b""),
        (
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nTransfer-Encoding: chunked\r\n\r\nc\r\n",
            b"\r\n0\r\n\r\n",
        ),
    ],
    ids=["keep-alive", "close", "http10", "ohne-laenge", "chunked-close"],
)
def test_antwort_kommt_an_auch_wenn_der_server_die_verbindung_schliesst(kopf, ende):
    """Schließt der Server (oder ein Proxy davor) nach jeder Antwort, war der Socket schon frei,
    als steuy die nächste Frist setzen wollte. Der Abgleich meldete dann „nicht erreichbar“."""
    server, _gesendet = stueckserver([kopf, b'{"ok": ', b"true}", ende])
    adresse = f"http://127.0.0.1:{server.getsockname()[1]}"
    status, inhalt = portalverbindung._sende("GET", adresse, "/", b"", {}, 5.0)
    server.close()
    assert (status, inhalt) == (200, b'{"ok": true}')


def test_antwort_wird_nie_ueber_die_obergrenze_gelesen(monkeypatch):
    """Eine Antwort in Stücken mit der Länge −1 brachte http.client dazu, bis zum Ende der
    Verbindung zu lesen, an der Obergrenze vorbei."""
    kopf = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n-1\r\n"
    server, gesendet = stueckserver([kopf, *[b"x" * 65536] * 400])  # gut 26 MB
    monkeypatch.setattr(portalverbindung, "MAX_ANTWORT", 1024 * 1024)
    adresse = f"http://127.0.0.1:{server.getsockname()[1]}"
    try:
        _status, inhalt = portalverbindung._sende("GET", adresse, "/", b"", {}, 5.0)
    except (OSError, http.client.HTTPException):
        inhalt = None
    server.close()
    assert sum(gesendet) > 1024 * 1024, "der Server hat mehr geschickt als erlaubt"
    # Über die Grenze hinaus höchstens ein Lesevorgang. Wie groß der ausfällt, bestimmt
    # der Puffer des Systems (auf macOS bis 128 kB), deshalb hier großzügig: weit unter 26 MB
    assert inhalt is None or len(inhalt) <= 2 * 1024 * 1024


def test_antwort_in_winzigen_stuecken_wird_an_der_obergrenze_abgebrochen(monkeypatch):
    """Tausende Ein-Byte-Stücke: Gesammelt wird in einem Puffer, und bei der Obergrenze ist
    Schluss, auch wenn der Server weiterschickt."""
    kopf = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
    server, _gesendet = stueckserver([kopf, b"1\r\nx\r\n" * 20_000])
    monkeypatch.setattr(portalverbindung, "MAX_ANTWORT", 2000)
    adresse = f"http://127.0.0.1:{server.getsockname()[1]}"
    status, inhalt = portalverbindung._sende("GET", adresse, "/", b"", {}, 5.0)
    server.close()
    assert status == 200 and 2000 < len(inhalt) <= 2000 + 65536
    assert isinstance(inhalt, bytes)


def test_nach_der_frist_laeuft_kein_faden_weiter(monkeypatch):
    """Auch wenn die Frist schon beim Verbindungsaufbau abläuft: Der Hintergrund-Aufruf hört
    auf, sobald er die Verbindung hat. Sonst blieben Fäden, Sockets und Daten liegen, und ein
    Aufruf käme noch an, nachdem steuy längst weitergemacht hat."""
    import socket
    import threading

    server, schluss = trickserver(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n")
    echt = socket.create_connection

    def langsam(*args, **kwargs):
        time.sleep(1.2)  # länger als die Frist
        return echt(*args, **kwargs)

    monkeypatch.setattr(socket, "create_connection", langsam)
    monkeypatch.setattr(portalverbindung, "NACHLAUF", 0.1)
    beginn = time.monotonic()
    with pytest.raises(OSError):
        portalverbindung._sende(
            "GET", f"http://127.0.0.1:{server.getsockname()[1]}", "/", b"", {}, 0.6
        )
    assert time.monotonic() - beginn < 1.0
    time.sleep(1.2)
    laufend = [f for f in threading.enumerate() if f.name == "kundenportal-aufruf"]
    schluss.set()
    server.close()
    assert laufend == []


def test_antwort_ohne_bestaetigung_gilt_nicht(app, verbunden, monkeypatch):
    """Ein „200 OK“ von irgendetwas unter der Adresse ist keine Bestätigung des Portals."""
    with app.app_context():
        for antwort in ((200, b""), (204, b""), (200, b"{}"), (200, b"[]"), (200, b"<html>")):
            monkeypatch.setattr(portalverbindung, "_sende", lambda *_a, antwort=antwort: antwort)
            with pytest.raises(portalabgleich.PortalFehler, match="kein steuy"):
                portalverbindung.ruf("DELETE", "/sync/v1/alles")
        # Der Webserver vor dem Portal darf „zu groß“ sagen: Das betrifft nur diesen Eintrag
        monkeypatch.setattr(portalverbindung, "_sende", lambda *_a: (413, b"<html>too large"))
        with pytest.raises(portalabgleich.PortalAblehnung):
            portalverbindung.ruf("PUT", "/sync/v1/belege/1/dateien/pdf", roh=b"x")


def test_nichts_ausser_portalfehler_verlaesst_den_aufruf(app, verbunden):
    with app.app_context():
        with pytest.raises(portalabgleich.PortalFehler):
            portalverbindung.ruf("GET", "/sync/v1/zustand\nX: y")
        with pytest.raises(portalabgleich.PortalFehler):
            portalverbindung.ruf("PUT", "/sync/v1/firma", {"name": "\ud800"})


def test_unerwarteter_fehler_im_aufruf_wird_zum_portalfehler(app, verbunden, monkeypatch):
    def kaputt(*_args):
        raise MemoryError

    monkeypatch.setattr(portalverbindung, "_sende", kaputt)
    with app.app_context(), pytest.raises(portalabgleich.PortalFehler):
        portalabgleich.zustand()


def test_gesperrter_link_bleibt_nach_alles_neu_nicht_im_portal(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session, monkeypatch
):
    """Link gesperrt, während das Portal nicht erreichbar war, danach „Alles neu übertragen“:
    Der alte Link darf nicht stehen bleiben."""
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    alt = schluessel_von(app, rechnung)
    abgleich(app)
    echt = portalverbindung._sende

    def weg(*_args):
        raise OSError("nicht erreichbar")

    monkeypatch.setattr(portalverbindung, "_sende", weg)
    angemeldet.post(f"/rechnungen/{rechnung.id}/kundenlink")
    monkeypatch.setattr(portalverbindung, "_sende", echt)
    monkeypatch.setattr(portalabgleich, "_pause_bis", 0.0)
    angemeldet.post("/einstellungen/kundenportal/abgleich", data={"alles": "1"})
    assert portal.test_client().get(f"/b/{alt}").status_code == 404
    assert portal.test_client().get(f"/b/{schluessel_von(app, rechnung)}").status_code == 200


def test_falscher_server_laesst_steuy_nichts_vergessen(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session, monkeypatch
):
    """Antwortet unter der Adresse vorübergehend etwas anderes (eine Wartungsseite mit 404 für
    alles), bricht der Lauf ab: Nichts gilt als zurückgezogen, nichts als abgelehnt. Danach
    stimmt der Stand wieder, ohne Wartezeit."""
    erste = lege_rechnung(app, angemeldet, admin, kunde)
    alt = schluessel_von(app, erste)
    abgleich(app)
    zweite = lege_rechnung(app, angemeldet, admin, kunde)
    neu = schluessel_von(app, zweite)  # müsste jetzt übertragen werden
    with app.app_context():
        kundenportal.sperre(kundenportal.aktueller_link(session.get(Rechnung, erste.id)), admin.id)
        session.commit()
    echt = portalverbindung._sende
    monkeypatch.setattr(portalverbindung, "_sende", lambda *_a: (404, b"<html>Wartung</html>"))
    with app.app_context(), pytest.raises(portalabgleich.PortalFehler, match="kein steuy"):
        portalabgleich.uebertrage()
    session.expire_all()
    assert not [
        e for e in session.scalars(select(PortalStand)) if e.pruefsumme[:1] in portalabgleich.WARTEN
    ]
    monkeypatch.setattr(portalverbindung, "_sende", echt)
    abgleich(app)
    assert portal.test_client().get(f"/b/{alt}").status_code == 404
    assert portal.test_client().get(f"/b/{neu}").status_code == 200


def test_abgelehntes_zurueckziehen_bleibt_vorgemerkt(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session, monkeypatch
):
    """Lehnt das Portal selbst ein Löschen ab, gilt der Link nicht als zurückgezogen."""
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    alt = schluessel_von(app, rechnung)
    abgleich(app)
    with app.app_context():
        kundenportal.sperre(
            kundenportal.aktueller_link(session.get(Rechnung, rechnung.id)), admin.id
        )
        session.commit()
    echt = portalverbindung._sende

    def lehnt_loeschen_ab(methode, *rest):
        if methode == "DELETE":
            return 409, b'{"fehler": "gerade nicht"}'
        return echt(methode, *rest)

    monkeypatch.setattr(portalverbindung, "_sende", lehnt_loeschen_ab)
    with app.app_context():
        ergebnis = portalabgleich.uebertrage()
    assert ergebnis.entfernt == 0 and any("nicht zurückgezogen" in p for p in ergebnis.probleme)
    monkeypatch.setattr(portalverbindung, "_sende", echt)
    abgleich(app)
    assert portal.test_client().get(f"/b/{alt}").status_code == 404


def test_abgelehnter_eintrag_bekommt_spaeter_eine_neue_chance(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session, monkeypatch
):
    """Ein einzelner Fehler beim Kunden darf nicht für immer den Kunden und seine Belege
    aussperren."""
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    schluessel = schluessel_von(app, rechnung)
    echt = portalverbindung._sende

    def einmal_kaputt(methode, adresse, pfad, *rest):
        if methode == "PUT" and pfad.startswith("/sync/v1/kunden/"):
            return 400, b'{"fehler": "geht gerade nicht"}'
        return echt(methode, adresse, pfad, *rest)

    monkeypatch.setattr(portalverbindung, "_sende", einmal_kaputt)
    ergebnis = abgleich(app)
    assert any("noch nicht im Portal" in p for p in ergebnis.probleme)
    monkeypatch.setattr(portalverbindung, "_sende", echt)
    # Der Beleg ist nicht als abgelehnt gemerkt, der Kunde wird nach einer Stunde neu versucht
    stand = session.scalars(select(PortalStand).where(PortalStand.art == "kunde")).one()
    stand.uebertragen_am = datetime.now(UTC) - portalabgleich.NEU_VERSUCHEN
    session.commit()
    abgleich(app)
    assert portal.test_client().get(f"/b/{schluessel}").status_code == 200


def test_neu_verbinden_leert_das_portal_zuerst(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    """Was im Portal liegt, ohne dass steuy davon weiß (alter Stand, fremde Einträge), ist
    nach dem Verbinden weg."""
    with portal.app_context():
        from portal.modelle import Kunde as PortalKunde
        from portal.modelle import db as portal_db

        portal_db.session.add(PortalKunde(nummer=4711, name="Untergeschoben"))
        portal_db.session.commit()
    with app.app_context():
        gewerbe = session.get(Gewerbe, 1)
        gewerbe.portal_aktiv = False
        session.commit()
        portalabgleich.speichere_einstellungen(
            gewerbe, {"portal_adresse": ADRESSE, "portal_aktiv": True}, admin.id
        )
    abgleich(app)
    with portal.app_context():
        assert portal_db.session.get(PortalKunde, 4711) is None


def test_ausschalten_nach_dem_anhalten_leert_trotzdem(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    schluessel = schluessel_von(app, rechnung)
    abgleich(app)
    with app.app_context():
        gewerbe = session.get(Gewerbe, 1)
        gewerbe.portal_aktiv = False  # wie nach „Angehalten“
        session.commit()
        portalabgleich.speichere_einstellungen(gewerbe, {"portal_adresse": ADRESSE}, admin.id)
    assert portal.test_client().get(f"/b/{schluessel}").status_code == 404


def test_ausschalten_ohne_erreichbares_portal_merkt_das_leeren_vor(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session, monkeypatch
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    schluessel = schluessel_von(app, rechnung)
    abgleich(app)
    echt = portalverbindung._sende

    def weg(*_args):
        raise OSError("nicht erreichbar")

    monkeypatch.setattr(portalverbindung, "_sende", weg)
    with app.app_context():
        gewerbe = session.get(Gewerbe, 1)
        geaendert = portalabgleich.speichere_einstellungen(
            gewerbe, {"portal_adresse": ADRESSE}, admin.id
        )
        assert "portal_leeren_spaeter" in geaendert
        assert portalabgleich.leeren_steht_aus()
        assert session.get(Gewerbe, 1).portal_aktiv is False
    assert portal.test_client().get(f"/b/{schluessel}").status_code == 200  # liegt noch dort
    monkeypatch.setattr(portalverbindung, "_sende", echt)
    with app.app_context():
        gewerbe = session.get(Gewerbe, 1)
        portalabgleich.speichere_einstellungen(
            gewerbe, {"portal_adresse": ADRESSE, "portal_aktiv": True}, admin.id
        )
        # Solange das Leeren aussteht, schiebt auch der Mailversand nichts hinüber
        portal.aufrufe.clear()
        assert portalabgleich.schiebe_beleg(session.get(Rechnung, rechnung.id)) is False
        assert portal.aufrufe == []
    abgleich(app)
    # Das Erste, was nach dem Einschalten hinübergeht, ist das Leeren
    schreibend = [a for a in portal.aufrufe if a[0] != "GET"]
    assert schreibend[0] == ("DELETE", "/sync/v1/alles")
    with app.app_context():
        assert not portalabgleich.leeren_steht_aus()
    assert portal.test_client().get(f"/b/{schluessel}").status_code == 200  # neu gefüllt


def test_scheiterndes_leeren_sagt_was_los_ist(app, verbunden, session, monkeypatch):
    """Ein älteres Portal kennt das Leeren nicht. steuy überträgt dann nichts und sagt, warum."""
    with app.app_context():
        portalabgleich.merke_leeren()
        session.commit()
        monkeypatch.setattr(
            portalverbindung, "_sende", lambda *_a: (404, b'{"fehler": "Not Found"}')
        )
        with pytest.raises(portalabgleich.PortalFehler, match="erst leeren.*aktualisieren"):
            portalabgleich.uebertrage()


def test_nur_der_neueste_kontocode_gilt(app, angemeldet, admin, kunde, bank, verbunden, session):
    nummer = session.get(Kontakt, kunde.id).kundennummer
    bitte = {"nr": 1, "art": "code_versenden", "daten": {"kundennummer": nummer, "zweck": "konto"}}
    with app.app_context():
        ausgang().clear()
        portalabgleich.verarbeite(bitte)
        erster = code_aus_mail(app)
        portalabgleich.verarbeite(bitte)
        zweiter = code_aus_mail(app)

        def eingabe(code):
            portalabgleich.verarbeite(
                {
                    "nr": 2,
                    "art": "konto_bestaetigen",
                    "daten": {"kundennummer": nummer, "code": code, "vorgang": "v" * 24},
                }
            )
            session.expire_all()
            return session.get(Kontakt, kunde.id).portal_konto_seit is not None

        if erster != zweiter:
            assert eingabe(erster) is False
        assert eingabe(zweiter) is True


def test_kontocode_gilt_nach_neuer_mailadresse_nicht_mehr(
    app, angemeldet, admin, kunde, bank, verbunden, session
):
    kontakt = session.get(Kontakt, kunde.id)
    with app.app_context():
        ausgang().clear()
        portalabgleich.verarbeite(
            {
                "nr": 1,
                "art": "code_versenden",
                "daten": {"kundennummer": kontakt.kundennummer, "zweck": "konto"},
            }
        )
        code = code_aus_mail(app)
        kontakt.email = "neu@cafe-sonnenschein.example"
        session.commit()
        portalabgleich.verarbeite(
            {
                "nr": 2,
                "art": "konto_bestaetigen",
                "daten": {"kundennummer": kontakt.kundennummer, "code": code, "vorgang": "v" * 24},
            }
        )
        session.expire_all()
        assert session.get(Kontakt, kunde.id).portal_konto_seit is None


def test_kontoversuche_ueber_der_grenze_loesen_keinen_aufruf_aus(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    nummer = session.get(Kontakt, kunde.id).kundennummer
    ereignis = {
        "nr": 1,
        "art": "konto_bestaetigen",
        "daten": {"kundennummer": nummer, "code": "00000000", "vorgang": "v" * 24},
    }
    with app.app_context():
        for _ in range(10):
            portalabgleich.verarbeite(ereignis)
        portal.aufrufe.clear()
        with pytest.raises(portalereignisse.Uebergangen):
            portalabgleich.verarbeite(ereignis)
        assert portal.aufrufe == []


def test_viele_code_bitten_sind_keine_flut(app, verbunden, kunde, session, monkeypatch):
    """Eine Bitte um einen Code kann jeder Besucher des Portals auslösen. Zu viele davon halten
    die Verbindung nicht an."""
    monkeypatch.setitem(portalereignisse.GRENZEN, "flut", (3, 3))
    nummer = session.get(Kontakt, kunde.id).kundennummer
    antwort = {
        "ereignisse": [
            {"nr": i, "art": "code_versenden", "daten": {"kundennummer": nummer, "zweck": "konto"}}
            for i in range(1, 30)
        ]
    }
    with app.app_context():
        portalereignisse._verarbeite_antwort(antwort, portalabgleich.Ergebnis())
        session.expire_all()
        assert session.get(Gewerbe, 1).portal_aktiv is True


@pytest.mark.parametrize(
    "antwort",
    [
        {"ereignisse": [{"nr": 1, "art": "boese\x00art\nZeile", "daten": {}}]},
        {"ereignisse": [{"nr": 1, "art": ["liste"], "daten": {}}]},
        {"instanz": "\ud800kaputt", "ereignisse": []},
        {"instanz": "x" * 5000, "ereignisse": "nix"},
    ],
)
def test_nichts_aus_der_antwort_entkommt_der_verarbeitung(app, verbunden, session, antwort):
    with app.app_context():
        portalereignisse._verarbeite_antwort(antwort, portalabgleich.Ergebnis())
        session.expire_all()
        zeilen = session.scalars(
            select(Protokoll).where(Protokoll.aktion == "kundenportal_ereignis_verworfen")
        ).all()
        # Freier Text aus dem Portal steht nie im Protokoll
        assert len(zeilen) == len([e for e in antwort["ereignisse"] if isinstance(e, dict)])
        assert all(z.details["art"] == "?" for z in zeilen)
        # Eine unlesbare Kennung der Installation wird nicht gemerkt
        assert session.get(PortalStand, ("instanz", "1")) is None


def test_neues_konto_wird_dem_inhaber_immer_gemeldet(
    app, angemeldet, admin, kunde, bank, verbunden, session, monkeypatch
):
    """Auch wenn die Mails an den Inhaber für heute aufgebraucht sind."""
    monkeypatch.setitem(portalereignisse.GRENZEN, "mail-inhaber", (0, 0))
    nummer = session.get(Kontakt, kunde.id).kundennummer
    with app.app_context():
        ausgang().clear()
        portalabgleich.verarbeite(
            {"nr": 1, "art": "code_versenden", "daten": {"kundennummer": nummer, "zweck": "konto"}}
        )
        portalabgleich.verarbeite(
            {
                "nr": 2,
                "art": "konto_bestaetigen",
                "daten": {"kundennummer": nummer, "code": code_aus_mail(app), "vorgang": "v" * 24},
            }
        )
        assert any("Neues Kundenkonto" in m["Subject"] for m in ausgang())


# ---------- Prüfrunde 4 ----------


def test_gesperrter_link_wird_auch_nach_einem_ausfall_zurueckgezogen(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session, monkeypatch
):
    """Der Link kam im Portal an, die Antwort aber nicht: steuy hat ihn vorgemerkt. Wird er
    während eines Ausfalls gesperrt, zieht der Abgleich ihn zurück, sobald das Portal wieder
    da ist."""
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    alt = schluessel_von(app, rechnung)
    echt = portalverbindung._sende

    def antwort_geht_verloren(methode, adresse, pfad, *rest):
        ergebnis = echt(methode, adresse, pfad, *rest)
        if methode == "PUT" and pfad.startswith("/sync/v1/links/"):
            raise OSError("Antwort verloren")
        return ergebnis

    monkeypatch.setattr(portalverbindung, "_sende", antwort_geht_verloren)
    with app.app_context(), pytest.raises(portalabgleich.PortalFehler):
        portalabgleich.gleiche_ab()
    assert portal.test_client().get(f"/b/{alt}").status_code == 200  # ist angekommen

    def weg(*_args):
        raise OSError("nicht erreichbar")

    monkeypatch.setattr(portalverbindung, "_sende", weg)
    antwort = angemeldet.post(f"/rechnungen/{rechnung.id}/kundenlink", follow_redirects=True)
    assert "gilt dort noch" in antwort.get_data(as_text=True)
    monkeypatch.setattr(portalverbindung, "_sende", echt)
    monkeypatch.setattr(portalabgleich, "_pause_bis", 0.0)
    abgleich(app)
    assert portal.test_client().get(f"/b/{alt}").status_code == 404
    assert portal.test_client().get(f"/b/{schluessel_von(app, rechnung)}").status_code == 200


def test_gesperrter_link_bleibt_vorgemerkt_wenn_etwas_anderes_antwortet(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session, monkeypatch
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    alt = schluessel_von(app, rechnung)
    abgleich(app)
    echt = portalverbindung._sende
    monkeypatch.setattr(portalverbindung, "_sende", lambda *_a: (404, b"<html>Wartung</html>"))
    angemeldet.post(f"/rechnungen/{rechnung.id}/kundenlink")
    monkeypatch.setattr(portalverbindung, "_sende", echt)
    monkeypatch.setattr(portalabgleich, "_pause_bis", 0.0)
    abgleich(app)
    assert portal.test_client().get(f"/b/{alt}").status_code == 404
    # Der neue Link ist sofort da, nicht erst nach einer Wartezeit
    assert portal.test_client().get(f"/b/{schluessel_von(app, rechnung)}").status_code == 200


def test_mailversand_wartet_nach_einem_fehlschlag_nicht_jedes_mal(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session, monkeypatch
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    link_von(app, rechnung)
    aufrufe = []

    def weg(*_args):
        aufrufe.append(1)
        raise OSError("nicht erreichbar")

    monkeypatch.setattr(portalverbindung, "_sende", weg)
    with app.app_context():
        beleg = session.get(Rechnung, rechnung.id)
        assert portalabgleich.schiebe_beleg(beleg) is False
        versuche = len(aufrufe)
        assert portalabgleich.schiebe_beleg(beleg) is False
        assert len(aufrufe) == versuche  # kein zweiter Versuch innerhalb der Pause


def test_mailversand_wartet_nicht_lange_auf_einen_laufenden_abgleich(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    link_von(app, rechnung)
    with app.app_context(), portalabgleich.allein() as frei:
        assert frei
        beleg = session.get(Rechnung, rechnung.id)
        beginn = time.monotonic()
        assert portalabgleich.schiebe_beleg(beleg) is False
        erste = time.monotonic() - beginn
        beginn = time.monotonic()
        assert portalabgleich.schiebe_beleg(beleg) is False
        zweite = time.monotonic() - beginn
    assert erste < 2.5 and zweite < 0.3


def test_bremse_fuer_wechsel_laesst_sich_nicht_umgehen(app, verbunden, session):
    """Zurückgespielter Stand und neue Installation teilen sich eine Bremse."""
    with app.app_context():
        leer = {"ereignisse": []}
        portalereignisse._verarbeite_antwort(
            {**leer, "instanz": "a" * 32}, portalabgleich.Ergebnis()
        )
        session.get(Gewerbe, 1).portal_ereignis_nr = 50
        session.commit()
        portalereignisse._verarbeite_antwort(
            {**leer, "instanz": "a" * 32, "letzte": 3}, portalabgleich.Ergebnis()
        )
        with pytest.raises(portalabgleich.PortalFehler, match="schon wieder"):
            portalereignisse._verarbeite_antwort(
                {**leer, "instanz": "b" * 32}, portalabgleich.Ergebnis()
            )


def test_bestehendes_konto_wird_nicht_noch_einmal_gemeldet(
    app, angemeldet, admin, kunde, bank, verbunden, session
):
    kontakt = session.get(Kontakt, kunde.id)
    seit = datetime(2026, 1, 1, tzinfo=UTC)
    kontakt.portal_konto_seit = seit
    session.commit()
    with app.app_context():
        ausgang().clear()
        portalabgleich.verarbeite(
            {
                "nr": 1,
                "art": "code_versenden",
                "daten": {"kundennummer": kontakt.kundennummer, "zweck": "konto"},
            }
        )
        code = code_aus_mail(app)
        ausgang().clear()
        portalabgleich.verarbeite(
            {
                "nr": 2,
                "art": "konto_bestaetigen",
                "daten": {"kundennummer": kontakt.kundennummer, "code": code, "vorgang": "v" * 24},
            }
        )
        session.expire_all()
        assert session.get(Kontakt, kunde.id).portal_konto_seit == seit
        assert ausgang() == []


def test_zu_grosse_datei_wird_nicht_jede_stunde_neu_hochgeladen(
    app, angemeldet, admin, kunde, bank, verbunden, portal, session, monkeypatch
):
    rechnung = lege_rechnung(app, angemeldet, admin, kunde)
    link_von(app, rechnung)
    echt = portalverbindung._sende

    def zu_gross(methode, adresse, pfad, *rest):
        if methode == "PUT" and "/dateien/" in pfad:
            return 413, b"<html>Request Entity Too Large</html>"
        return echt(methode, adresse, pfad, *rest)

    monkeypatch.setattr(portalverbindung, "_sende", zu_gross)
    abgleich(app)
    stand = session.scalars(select(PortalStand).where(PortalStand.art == "datei")).one()
    assert stand.pruefsumme.startswith(portalabgleich.ZU_GROSS)
    stand.uebertragen_am = datetime.now(UTC) - portalabgleich.NEU_VERSUCHEN * 2
    session.commit()
    portal.aufrufe.clear()
    abgleich(app)
    assert not any("/dateien/" in pfad for _, pfad in portal.aufrufe)
