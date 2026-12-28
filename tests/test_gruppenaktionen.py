"""Mehrere Zeilen ankreuzen und gemeinsam erledigen, dazu „Löschen“ in der Vorschau."""

import io
import re
import zipfile

import pytest
from sqlalchemy import select

from app.models import Beleg, Buchung, Kontakt, Protokoll, Rechnung, WiederkehrendeRechnung
from app.services.artikel import lege_artikel_an
from app.services.rechnungen import neuer_entwurf
from app.web.gruppen import AKTIONEN
from tests.conftest import ADMIN_PASSWORT, neuer_nutzer
from tests.test_belege import ausgabe, hochladen, text_pdf
from tests.test_rechnungen import bank, entwurf, kunde  # noqa: F401
from tests.test_wiederkehrend import vorlage  # noqa: F401
from tests.test_zahlungen import HEUTE, rechnung  # noqa: F401

HX = {"HX-Request": "true"}
ZAHLUNG = {"bezahlt_am": HEUTE.isoformat(), "zahlungsart": "ueberweisung"}


def gruppe(client, aktion, *auswahl, **mehr):
    daten = {"aktion": aktion, "auswahl": list(auswahl), "zurueck": "/rechnungen?filter=alle"}
    return client.post("/gruppenaktion", data={**daten, **mehr})


def meldung(client) -> str:
    return client.get("/rechnungen").get_data(as_text=True)


def anmelden(app, session, rolle):
    neuer_nutzer(session, f"{rolle}@x.example", rolle)
    client = app.test_client()
    client.post("/anmelden", data={"email": f"{rolle}@x.example", "passwort": ADMIN_PASSWORT})
    return client


# ---------- Löschen ----------


def test_loeschen_nimmt_nur_entwuerfe(angemeldet, admin, rechnung, session):  # noqa: F811
    leer = [neuer_entwurf(admin.id).id for _ in range(2)]
    antwort = gruppe(
        angemeldet, "loeschen", *(f"rechnung-{i}" for i in leer), f"rechnung-{rechnung.id}"
    )
    assert antwort.headers["Location"] == "/rechnungen?filter=alle"
    seite = meldung(angemeldet)
    assert "2 Einträge gelöscht." in seite
    assert f"Übersprungen: {rechnung.nummer}" in seite and "festgeschrieben" in seite
    session.expire_all()
    assert list(session.scalars(select(Rechnung.id))) == [rechnung.id]
    geloescht = select(Protokoll).where(Protokoll.aktion == "rechnung_entwurf_geloescht")
    assert len(session.execute(geloescht).all()) == 2


def test_buchungen_loeschen(angemeldet, admin, session):
    b = ausgabe(session, admin)
    gruppe(angemeldet, "loeschen", f"buchung-{b.id}")
    assert session.execute(select(Buchung.id)).first() is None


def test_vorschau_hat_loeschen_nur_bei_entwuerfen(angemeldet, admin, rechnung):  # noqa: F811
    leer = neuer_entwurf(admin.id)
    seite = angemeldet.get(f"/rechnungen/{leer.id}/vorschau-spalte", headers=HX)
    text = seite.get_data(as_text=True)
    assert "Löschen</button>" in text and "Entwurf endgültig löschen?" in text
    fest = angemeldet.get(f"/rechnungen/{rechnung.id}/vorschau-spalte", headers=HX)
    assert "Löschen</button>" not in fest.get_data(as_text=True)


def test_vorschau_neuer_belege_hat_verwerfen(angemeldet, session):
    hochladen(angemeldet, ("a.pdf", text_pdf("Rechnung A")))
    beleg = session.execute(select(Beleg)).scalar_one()
    adresse = f"/belege/{beleg.id}/vorschau-spalte"
    assert "Verwerfen</button>" in angemeldet.get(adresse, headers=HX).get_data(as_text=True)
    gruppe(angemeldet, "verwerfen", f"beleg-{beleg.id}")
    session.refresh(beleg)
    assert beleg.verworfen
    assert "Verwerfen</button>" not in angemeldet.get(adresse, headers=HX).get_data(as_text=True)


# ---------- Bezahlt ----------


def test_als_bezahlt_erfassen(angemeldet, admin, rechnung, session):  # noqa: F811
    leer = neuer_entwurf(admin.id)
    gruppe(angemeldet, "bezahlt", f"rechnung-{rechnung.id}", f"rechnung-{leer.id}", **ZAHLUNG)
    session.refresh(rechnung)
    assert rechnung.status == "bezahlt" and rechnung.offen_cent == 0
    assert rechnung.zahlungen[0].datum == HEUTE
    assert "1 Zahlung erfasst." in meldung(angemeldet)
    # Noch einmal: nichts wird doppelt gebucht
    gruppe(angemeldet, "bezahlt", f"rechnung-{rechnung.id}", **ZAHLUNG)
    session.refresh(rechnung)
    assert len(rechnung.zahlungen) == 1


@pytest.mark.parametrize("falsch", [{"bezahlt_am": ""}, {"zahlungsart": "muscheln"}])
def test_bezahlt_braucht_datum_und_art(angemeldet, rechnung, session, falsch):  # noqa: F811
    gruppe(angemeldet, "bezahlt", f"rechnung-{rechnung.id}", **{**ZAHLUNG, **falsch})
    session.refresh(rechnung)
    assert rechnung.status == "offen"


# ---------- Stammdaten und Vorlagen ----------


def test_kontakte_archivieren_und_tag(angemeldet, session, kunde):  # noqa: F811
    wahl = f"kontakt-{kunde.id}"
    gruppe(angemeldet, "tag", wahl, tag=" Stamm,kunde ")
    gruppe(angemeldet, "tag", wahl, tag="STAMM KUNDE")  # gibt es schon
    gruppe(angemeldet, "tag", wahl, tag="  ")
    kontakt = session.get(Kontakt, kunde.id, populate_existing=True)
    assert kontakt.tags == ["Stamm kunde"]
    gruppe(angemeldet, "archivieren", wahl)
    session.refresh(kontakt)
    assert kontakt.archiviert
    gruppe(angemeldet, "wiederherstellen", wahl)
    session.refresh(kontakt)
    assert not kontakt.archiviert


def test_vorlagen_pausieren_fortsetzen_loeschen(angemeldet, vorlage, session):  # noqa: F811
    wahl = f"vorlage-{vorlage.id}"
    gruppe(angemeldet, "pausieren", wahl)
    session.refresh(vorlage)
    assert not vorlage.aktiv
    gruppe(angemeldet, "fortsetzen", wahl)
    session.refresh(vorlage)
    assert vorlage.aktiv
    gruppe(angemeldet, "loeschen", wahl)
    assert session.execute(select(WiederkehrendeRechnung.id)).first() is None


def test_versandvorlage_nur_mit_versandrecht(app, angemeldet, vorlage, session):  # noqa: F811
    vorlage.versand = "senden"
    session.commit()
    kollege = anmelden(app, session, "mitarbeiter")
    for aktion in ("pausieren", "loeschen"):
        gruppe(kollege, aktion, f"vorlage-{vorlage.id}")
    session.refresh(vorlage)
    assert vorlage.aktiv


# ---------- Dateien ----------


def test_dateien_als_zip(angemeldet, admin, rechnung, session):  # noqa: F811
    hochladen(angemeldet, ("a.pdf", text_pdf("Rechnung A")), ("A.pdf", text_pdf("Rechnung B")))
    belege = list(session.scalars(select(Beleg.id).order_by(Beleg.id)))
    leer = neuer_entwurf(admin.id)
    auswahl = [f"rechnung-{rechnung.id}", f"rechnung-{leer.id}", *(f"beleg-{i}" for i in belege)]
    antwort = angemeldet.post("/gruppenaktion/dateien", data={"auswahl": auswahl})
    assert antwort.mimetype == "application/zip"
    with zipfile.ZipFile(io.BytesIO(antwort.data)) as archiv:
        namen = archiv.namelist()
        assert len(namen) == 3 == len({n.casefold() for n in namen})
        assert any(rechnung.nummer in n for n in namen)
        assert all(archiv.read(n).startswith(b"%PDF") for n in namen)


def test_ohne_dateien_ein_hinweis(angemeldet, admin):
    leer = neuer_entwurf(admin.id)
    antwort = angemeldet.post("/gruppenaktion/dateien", data={"auswahl": f"rechnung-{leer.id}"})
    assert antwort.status_code == 302 and "keine Dateien" in meldung(angemeldet)


# ---------- Rechte und Eingaben ----------


def test_jede_aktion_prueft_ihr_recht(app, session, admin):
    """Steuerberater sehen alles und ändern nichts, egal was die Anfrage behauptet."""
    leser = anmelden(app, session, "steuerberater")
    for name, aktion in AKTIONEN.items():
        for typ in aktion.fuer:
            erwartet = 302 if typ == "meldung" else 403
            assert gruppe(leser, name, f"{typ}-1").status_code == erwartet, (name, typ)


def test_eine_verbotene_zeile_stoppt_alles(app, session, admin, rechnung):  # noqa: F811
    leer = neuer_entwurf(admin.id)
    leser = anmelden(app, session, "steuerberater")
    assert gruppe(leser, "loeschen", f"rechnung-{leer.id}").status_code == 403
    assert session.get(Rechnung, leer.id, populate_existing=True) is not None


@pytest.mark.parametrize(
    ("aktion", "auswahl"),
    [
        ("gibtsnicht", "rechnung-1"),
        ("loeschen", "nutzer-1"),
        ("loeschen", "kontakt-1"),
        ("loeschen", "rechnung-0"),
        ("loeschen", "rechnung-99999999999"),
        ("loeschen", "rechnung-4294967296"),
        ("loeschen", "rechnung-²"),
    ],
)
def test_unsinn_wird_abgelehnt(angemeldet, aktion, auswahl):
    assert gruppe(angemeldet, aktion, auswahl).status_code == 400


def test_grenzen_und_leere_auswahl(angemeldet):
    assert gruppe(angemeldet, "loeschen").status_code == 302
    assert "Nichts ausgewählt." in meldung(angemeldet)
    viele = [f"rechnung-{i}" for i in range(1, 502)]
    assert gruppe(angemeldet, "loeschen", *viele).status_code == 400
    # Schon weg: kein Fehler
    assert gruppe(angemeldet, "loeschen", "rechnung-999999").status_code == 302


def test_zurueck_nur_auf_eigene_seiten(angemeldet):
    antwort = gruppe(angemeldet, "loeschen", zurueck="https://boese.example/")
    assert antwort.headers["Location"] == "/"


def test_ohne_anmeldung_gesperrt(client, admin):
    for adresse in ("/gruppenaktion", "/gruppenaktion/dateien"):
        antwort = client.post(adresse, data={"aktion": "loeschen", "auswahl": "rechnung-1"})
        assert antwort.status_code == 302 and "/anmelden" in antwort.headers["Location"]


# ---------- Oberfläche ----------


def test_alle_listen_haben_kaestchen(angemeldet, admin, rechnung, kunde, vorlage, session):  # noqa: F811
    neuer_entwurf(admin.id, "angebot")
    ausgabe(session, admin)
    hochladen(angemeldet, ("a.pdf", text_pdf("Rechnung A")))
    lege_artikel_an(
        {"typ": "service", "bezeichnung": "Beratung", "einheit": "Stunde", "preis_cent": 5000},
        admin.id,
    )
    for adresse in (
        "/rechnungen",
        "/angebote",
        "/belege?filter=pruefen",
        "/belege?filter=alle",
        "/belege?filter=entwuerfe",
        "/kontakte",
        "/artikel",
        "/wiederkehrend",
    ):
        seite = angemeldet.get(adresse).get_data(as_text=True)
        assert 'class="auswahlkasten"' in seite, adresse
        assert "data-alle-auswaehlen" in seite and 'id="gruppe"' in seite, adresse


def test_enter_im_feld_loescht_nie(angemeldet, kunde, rechnung):  # noqa: F811
    """Enter im Feld drückt den ersten Knopf der Leiste, das muss der zum Feld sein."""
    for adresse, wert in (("/kontakte", "tag"), ("/rechnungen", "bezahlt")):
        seite = angemeldet.get(adresse).get_data(as_text=True)
        leiste = seite[seite.index('id="gruppe"') :]
        erster = next(k for k in re.findall(r"<button[^>]*>", leiste) if 'type="submit"' in k)
        assert f'value="{wert}"' in erster


def test_nur_lesende_sehen_keine_aendernden_knoepfe(app, session, admin, rechnung, kunde):  # noqa: F811
    leser = anmelden(app, session, "steuerberater")
    seite = leser.get("/rechnungen").get_data(as_text=True)
    assert "Dateien laden" in seite and 'name="aktion"' not in seite
    assert "auswahlkasten" not in leser.get("/kontakte").get_data(as_text=True)
