"""Enter im Belegeditor darf keine Position löschen: Der Browser löst dabei den ersten
Absende-Knopf des Formulars aus."""

import re

from tests.test_rechnungen import bank, entwurf, kunde  # noqa: F401


def erster_absendeknopf(seite: str) -> str:
    formular = seite[seite.index('id="editor"') :]
    return next(k for k in re.findall(r"<button[^>]*>", formular) if 'type="submit"' in k)


def test_erster_knopf_speichert_nur(angemeldet, entwurf):  # noqa: F811
    vorlage = angemeldet.post("/wiederkehrend/neu", follow_redirects=True)
    for antwort in (angemeldet.get(f"/rechnungen/{entwurf.id}/bearbeiten"), vorlage):
        assert 'value="speichern"' in erster_absendeknopf(antwort.get_data(as_text=True))


def test_enter_springt_ins_naechste_feld(angemeldet):
    js = angemeldet.get("/static/js/positionen.js").get_data(as_text=True)
    assert 'e.key !== "Enter"' in js and "rechnungseditor" in js


def test_enter_beim_ziel_speichert(angemeldet):
    angemeldet.post("/ziel", data={"art": "umsatz", "wert": "1000"})
    seite = angemeldet.get("/").get_data(as_text=True)
    assert seite.index(">Speichern</button>") < seite.index(">Ziel entfernen</button>")
