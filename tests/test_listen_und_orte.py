"""Ort zur Postleitzahl, Suchen und Sortieren in Listen, Diagramm, Absenderzeile."""

from datetime import date
from types import SimpleNamespace

import pytest

from app.domain import diagramm
from app.domain.drucklayout import ABSENDER_PT, absender_pt
from app.models import Kontakt
from app.services.belegliste import Zeile, lies_ansicht, natuerlich, sortiere, suche
from app.services.orte import orte_zur_plz

# ---------- Postleitzahl ----------


@pytest.mark.parametrize(
    ("plz", "land", "ort"),
    [("80331", "", "München"), ("1010", "Österreich", "Wien"), ("8001", "Schweiz", "Zürich")]
    + [("00000", "", None), ("8033", "", None), ("80331", "Frankreich", None), ("abc", "", None)],
)
def test_ort_zur_plz(plz, land, ort, app):
    assert orte_zur_plz(plz, land, eigene=False)["ort"] == ort


def test_mehrere_orte_werden_zur_wahl_gestellt(app):
    ergebnis = orte_zur_plz("01945", eigene=False)
    assert ergebnis["ort"] is None and len(ergebnis["orte"]) > 1


def test_eigene_kontakte_gehen_vor(angemeldet, session):
    session.add(
        Kontakt(
            kundennummer=10001,
            ist_kunde=True,
            art="firma",
            firmenname="Test",
            plz="80331",
            ort="Musterort",
        )
    )
    session.commit()
    assert angemeldet.get("/orte?plz=80331").json["ort"] == "Musterort"


def test_ohne_anmeldung_keine_orte_aus_kontakten(client, admin, session):
    session.add(
        Kontakt(
            kundennummer=10001,
            ist_kunde=True,
            art="firma",
            firmenname="Test",
            plz="80331",
            ort="Musterort",
        )
    )
    session.commit()
    antwort = client.get("/orte?plz=80331")
    assert antwort.status_code == 200 and "Musterort" not in antwort.get_data(as_text=True)


# ---------- Listen ----------


def zeile(partner="", nummer="", cent=0, tag=1):
    return Zeile("beleg", SimpleNamespace(id=1), partner, nummer, date(2026, 1, tag), cent)


ZEILEN = [
    zeile("Bäcker Köhler", "RE0010", 2380, 3),
    zeile("Anna Beispiel", "RE0002", 119900, 1),
    zeile("Zoo Muster", "", 500, 2),
]


def nummern(zeilen):
    return [z.nummer for z in zeilen]


def test_nummern_sortieren_natuerlich_und_leere_am_ende():
    assert nummern(sortiere(ZEILEN, "nummer", "auf")) == ["RE0002", "RE0010", ""]
    assert nummern(sortiere(ZEILEN, "nummer", "ab")) == ["RE0010", "RE0002", ""]
    assert natuerlich("RE2") < natuerlich("RE10")


def test_sortieren_nach_betrag_datum_und_name():
    assert [z.betrag_cent for z in sortiere(ZEILEN, "betrag", "ab")] == [119900, 2380, 500]
    assert [z.datum.day for z in sortiere(ZEILEN, "datum", "auf")] == [1, 2, 3]
    assert [z.partner[0] for z in sortiere(ZEILEN, "partner", "auf")] == ["A", "B", "Z"]


@pytest.mark.parametrize(
    ("text", "treffer"),
    [
        ("re 2", ["RE0002"]),
        ("RE-0010", ["RE0010"]),
        ("koehler", ["RE0010"]),
        ("23,80", ["RE0010"]),
        ("anna beispiel", ["RE0002"]),
        ("gibtsnicht", []),
        ("", ["RE0010", "RE0002", ""]),
    ],
)
def test_suche_nach_name_nummer_betrag(text, treffer):
    assert nummern(suche(ZEILEN, text)) == treffer


def test_unbekannte_sortierung_faellt_auf_datum_zurueck():
    ansicht = lies_ansicht({"sort": "__class__", "richtung": "quer"}, ("datum", "nummer"))
    assert (ansicht["sort"], ansicht["richtung"]) == ("datum", "ab")


@pytest.mark.parametrize("pfad", ["/belege?filter=alle", "/rechnungen", "/angebote"])
def test_listen_mit_suche_und_teilantwort(angemeldet, pfad):
    trenner = "&" if "?" in pfad else "?"
    ganz = angemeldet.get(f"{pfad}{trenner}q=muster&sort=nummer&richtung=ab")
    assert ganz.status_code == 200 and "Sortieren nach" in ganz.get_data(as_text=True)
    teil = angemeldet.get(f"{pfad}{trenner}q=muster", headers={"HX-Request": "true"})
    assert teil.status_code == 200 and "<html" not in teil.get_data(as_text=True)


# ---------- Diagramm ----------


def test_diagramm_ohne_werte():
    assert diagramm.baue([0] * 12, [0] * 12) is None


def test_kurve_schiesst_nie_unter_null():
    d = diagramm.baue([0, 0, 500000, 0, 0, 100, 0, 0, 0, 0, 0, 0], [0] * 12)
    zahlen = [z for teil in d.linien["einnahmen"][1:].split("C") for z in teil.split()]
    hoehen = [float(z.split(",")[1]) for z in zahlen]
    assert max(hoehen) <= d.null + 0.05


def test_achse_mit_runden_schritten_und_ende_im_aktuellen_monat():
    d = diagramm.baue([123456, 0, 0] + [0] * 9, [0] * 12, bis_monat=3)
    assert d.striche[-1][1] == "0 €" and d.striche[0][1] == "1.250 €"
    assert [m["sichtbar"] for m in d.monate].count(True) == 3


# ---------- Absenderzeile ----------


def test_absenderzeile_wird_kleiner_statt_breiter():
    kurz = absender_pt("Max Muster · Weg 1 · 12345 Ort")
    lang = absender_pt("Muster Fotografie und Videoproduktion · Lange Musterstraße 123 · 12345 Ort")
    assert kurz == ABSENDER_PT[1] and ABSENDER_PT[0] <= lang < kurz
    assert absender_pt("") == ABSENDER_PT[1]
