"""Benachrichtigungen: was Kunden getan haben, steht auf dem Dashboard, bis man es abhakt."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.models import Benachrichtigung, BenachrichtigungGelesen
from app.services import benachrichtigungen as dienst
from app.services.export import TABELLEN
from tests.conftest import ADMIN_PASSWORT, neuer_nutzer
from tests.test_angebote import angebot  # noqa: F401
from tests.test_kundenportal import angebot_link, freischalten, gast, portal  # noqa: F401
from tests.test_rechnungen import bank, kunde  # noqa: F401

HX = {"HX-Request": "true"}


@pytest.fixture
def meldungen(app, session, admin):
    """Drei Meldungen, älteste zuerst."""
    with app.app_context():
        for name in ("Erste", "Zweite", "Dritte"):
            dienst.melde("konto_geloescht", name, kunde="Café Sonnenschein")
            dienst.db.session.commit()
    return list(session.scalars(select(Benachrichtigung).order_by(Benachrichtigung.id)))


def neu(app, nutzer) -> list[str]:
    with app.app_context():
        return [e.meldung.titel for e in dienst.liste(nutzer, True, 50)]


def entscheide(gast, schluessel, entscheidung, **mehr):  # noqa: F811
    daten = {"entscheidung": entscheidung, "name": "Max Beispiel", "verbindlich": "ja", **mehr}
    assert gast.post(f"/k/{schluessel}/entscheiden", data=daten).status_code == 302


# ---------- Entstehen ----------


@pytest.mark.parametrize(
    ("entscheidung", "ergebnis"), [("annehmen", "angenommen"), ("ablehnen", "abgelehnt")]
)
def test_entscheidung_zum_angebot_steht_auf_dem_dashboard(
    angemeldet,
    gast,  # noqa: F811
    angebot,  # noqa: F811
    angebot_link,  # noqa: F811
    session,
    entscheidung,
    ergebnis,  # noqa: F811
):
    entscheide(gast, angebot_link, entscheidung, kommentar="Gern\nim <b>Januar</b>")
    meldung = session.execute(select(Benachrichtigung)).scalar_one()
    assert meldung.art == f"angebot_{ergebnis}" and meldung.objekt_id == angebot.id
    seite = angemeldet.get("/").get_data(as_text=True)
    assert f"Angebot {angebot.nummer} {ergebnis}" in seite
    assert "Gern im &lt;b&gt;Januar&lt;/b&gt;" in seite
    # Ein Klick führt zum Angebot und hakt die Meldung ab
    antwort = angemeldet.get(f"/benachrichtigungen/{meldung.id}")
    assert antwort.headers["Location"] == f"/rechnungen/{angebot.id}"
    assert "Nichts Neues." in angemeldet.get("/").get_data(as_text=True)


def test_selbst_entschieden_gibt_keine_meldung(angemeldet, angebot, session):  # noqa: F811
    angemeldet.post(f"/rechnungen/{angebot.id}/annehmen")
    assert session.execute(select(Benachrichtigung)).first() is None


def test_unbekannte_art_und_lange_texte(app, admin, session):
    with app.app_context():
        with pytest.raises(ValueError, match="unbekannte Art"):
            dienst.melde("gibtsnicht", "x")
        dienst.melde("anfrage", "T" * 500, kunde="K" * 500, nachricht="N" * 900)
        dienst.db.session.commit()
    meldung = session.execute(select(Benachrichtigung)).scalar_one()
    assert (len(meldung.titel), len(meldung.kunde), len(meldung.nachricht)) == (200, 200, 300)


def test_nach_einem_jahr_verschwinden_meldungen(app, session, meldungen):
    meldungen[0].erstellt_am = datetime.now(UTC) - timedelta(days=366)
    session.commit()
    with app.app_context():
        dienst.melde("konto_geloescht", "Vierte")
        dienst.db.session.commit()
    titel = set(session.scalars(select(Benachrichtigung.titel)))
    assert titel == {"Zweite", "Dritte", "Vierte"}


# ---------- Abhaken ----------


def test_einzeln_gelesen_und_wieder_ungelesen(app, angemeldet, admin, meldungen):
    adresse = f"/benachrichtigungen/{meldungen[1].id}/gelesen"
    stueck = angemeldet.post(adresse, data={"ansicht": "dashboard"}, headers=HX)
    text = stueck.get_data(as_text=True)
    assert "<html" not in text and "Zweite" not in text and "Erste" in text
    assert 'hx-swap-oob="true"' in text  # die Glocke zählt mit
    assert neu(app, admin) == ["Dritte", "Erste"]
    angemeldet.post(adresse, headers=HX)  # zweimal schadet nicht
    alle = angemeldet.get("/benachrichtigungen?ansicht=alle").get_data(as_text=True)
    assert "Zweite" in alle and ">Ungelesen</button>" in alle
    ohne_js = angemeldet.post(adresse, data={"neu": "1", "ansicht": "alle"})
    assert ohne_js.status_code == 302 and "ansicht=alle" in ohne_js.headers["Location"]
    assert neu(app, admin) == ["Dritte", "Zweite", "Erste"]


def test_alle_gelesen_laesst_spaeter_dazugekommenes_neu(app, angemeldet, admin, meldungen):
    antwort = angemeldet.post(
        "/benachrichtigungen/gelesen", data={"bis_id": meldungen[1].id, "ansicht": "dashboard"}
    )
    assert antwort.headers["Location"] == "/"
    assert neu(app, admin) == ["Dritte"]


@pytest.mark.parametrize("bis", ["", "-1", "abc", "9" * 30])
def test_alle_gelesen_prueft_die_nummer(angemeldet, meldungen, bis):
    assert angemeldet.post("/benachrichtigungen/gelesen", data={"bis_id": bis}).status_code == 400


def test_gelesen_gilt_je_person(app, angemeldet, admin, session, meldungen):
    kollege = neuer_nutzer(session, "kollege@x.example", "mitarbeiter")
    angemeldet.post("/benachrichtigungen/gelesen", data={"bis_id": meldungen[-1].id})
    assert neu(app, admin) == [] and len(neu(app, kollege)) == 3


def test_neue_kollegen_bekommen_nicht_alles_alte(app, session, meldungen):
    meldungen[0].erstellt_am = datetime.now(UTC) - timedelta(days=60)
    session.commit()
    kollege = neuer_nutzer(session, "kollege@x.example", "mitarbeiter")
    assert neu(app, kollege) == ["Dritte", "Zweite"]


def test_gruppenaktion_im_postfach(app, angemeldet, admin, meldungen):
    auswahl = [f"meldung-{m.id}" for m in meldungen[:2]]
    angemeldet.post("/gruppenaktion", data={"aktion": "gelesen", "auswahl": auswahl})
    assert neu(app, admin) == ["Dritte"]
    angemeldet.post("/gruppenaktion", data={"aktion": "ungelesen", "auswahl": auswahl[:1]})
    assert neu(app, admin) == ["Dritte", "Erste"]


# ---------- Ziele, Rechte, Rand ----------


def test_fehlt_das_ziel_bleibt_es_beim_postfach(app, angemeldet, session):
    with app.app_context():
        dienst.melde("angebot_angenommen", "Weg", objekt_id=999999)
        dienst.db.session.commit()
    meldung = session.execute(select(Benachrichtigung)).scalar_one()
    antwort = angemeldet.get(f"/benachrichtigungen/{meldung.id}")
    assert antwort.headers["Location"] == "/benachrichtigungen?ansicht=alle"
    assert angemeldet.get("/benachrichtigungen/999999").status_code == 404


def test_portal_einstellungen_nur_mit_recht(app, session, admin):
    with app.app_context():
        dienst.melde("portal_angehalten", "Angehalten")
        dienst.db.session.commit()
    meldung = session.execute(select(Benachrichtigung)).scalar_one()
    neuer_nutzer(session, "kollege@x.example", "mitarbeiter")
    client = app.test_client()
    client.post("/anmelden", data={"email": "kollege@x.example", "passwort": ADMIN_PASSWORT})
    antwort = client.get(f"/benachrichtigungen/{meldung.id}")
    assert antwort.headers["Location"].startswith("/benachrichtigungen")


def test_seiten_blaettern(app, angemeldet, admin):
    with app.app_context():
        for i in range(32):
            dienst.melde("konto_geloescht", f"Meldung {i:02d}")
        dienst.db.session.commit()
    erste = angemeldet.get("/benachrichtigungen").get_data(as_text=True)
    zweite = angemeldet.get("/benachrichtigungen?seite=2").get_data(as_text=True)
    assert erste.count('class="postfachzeile') == 30 and zweite.count('class="postfachzeile') == 2
    assert angemeldet.get("/benachrichtigungen?seite=²").status_code == 200
    assert "32 neue ansehen" in angemeldet.get("/").get_data(as_text=True)


def test_ohne_anmeldung_gesperrt(client, admin):
    for antwort in (
        client.get("/benachrichtigungen"),
        client.get("/benachrichtigungen/1"),
        client.post("/benachrichtigungen/gelesen", data={"bis_id": "1"}),
    ):
        assert antwort.status_code == 302 and "/anmelden" in antwort.headers["Location"]


def test_konto_loeschen_nimmt_den_lesestand_mit(app, session, meldungen):
    kollege = neuer_nutzer(session, "kollege@x.example", "mitarbeiter")
    with app.app_context():
        dienst.markiere_gelesen(kollege, meldungen[0].id)
    session.delete(kollege)
    session.commit()
    assert session.execute(select(BenachrichtigungGelesen)).first() is None


def test_plz_sperre_erscheint_im_postfach(app, gast, angebot, portal, session):  # noqa: F811
    from tests.test_kundenportal import schluessel

    s = schluessel(app, angebot)
    from app.models import Kundenlink

    link = session.execute(select(Kundenlink)).scalar_one()
    link.fehlversuche = 19
    session.commit()
    freischalten(gast, s, "00000")
    arten = list(session.scalars(select(Benachrichtigung.art)))
    assert arten == ["link_gesperrt"]


def test_export_enthaelt_die_tabelle():
    namen = {t if isinstance(t, str) else getattr(t, "__tablename__", str(t)) for t in TABELLEN}
    assert "benachrichtigung" in namen
