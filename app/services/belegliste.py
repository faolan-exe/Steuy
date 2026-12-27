"""Suchen und Sortieren in den Listen für Belege, Rechnungen und Angebote.

Alle Listen arbeiten gleich: Jeder Eintrag wird zu einer Zeile mit Partner, Nummer, Datum und
Betrag. Gesucht wird in allen Texten der Zeile, Nummern sortieren natürlich (RE2 vor RE10).
"""

import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from app.models import Beleg, Buchung, Rechnung
from app.services.suche import MAX_WOERTER, MAX_ZEICHEN, _betragsbereich
from app.services.suchnorm import norm

SORTIERUNGEN = {
    "datum": "Datum",
    "nummer": "Nummer",
    "partner": "Name",
    "betrag": "Betrag",
    "status": "Status",
    "kategorie": "Kategorie",
    "faellig": "Fällig",
}
# Zahlen und Tage zuerst absteigend (das Neueste und Größte oben), Texte und Nummern von vorn
ABSTEIGEND = {"datum", "betrag", "faellig"}


@dataclass(frozen=True)
class Zeile:
    typ: str  # buchung, rechnung oder beleg
    objekt: Any
    partner: str
    nummer: str
    datum: date | None
    betrag_cent: int
    status: str = ""
    kategorie: str = ""
    faellig: date | None = None
    weitere: tuple[str, ...] = ()

    @property
    def id(self) -> int:
        return self.objekt.id


def aus_buchung(b: Buchung) -> Zeile:
    return Zeile(
        "buchung",
        b,
        partner=b.partner or "",
        nummer=b.belegnummer or "",
        datum=b.belegdatum,
        betrag_cent=b.betrag_cent or 0,
        status=b.zahlstatus,
        kategorie=b.kategorie.name if b.kategorie else "",
        weitere=(b.beschreibung or "", "Einnahme" if b.art == "einnahme" else "Ausgabe"),
    )


def aus_rechnung(r: Rechnung) -> Zeile:
    return Zeile(
        "rechnung",
        r,
        partner=r.empfaenger_name or (r.kontakt.name if r.kontakt else ""),
        nummer=r.nummer or "",
        datum=r.rechnungsdatum,
        betrag_cent=r.summe_cent or 0,
        status=r.status,
        faellig=r.gueltig_bis if r.belegart == "angebot" else r.faellig_am,
        weitere=(r.belegname, r.titel or ""),
    )


def aus_beleg(b: Beleg) -> Zeile:
    v = b.vorschlag or {}
    return Zeile(
        "beleg",
        b,
        partner=v.get("lieferant") or "",
        nummer=v.get("belegnummer") or "",
        datum=b.hochgeladen_am.date(),
        betrag_cent=v.get("betrag_cent") or 0,
        weitere=(b.dateiname,),
    )


def natuerlich(text: str) -> list[tuple[int, int, str]]:
    """Sortierschlüssel: Ziffernfolgen zählen als Zahl, also RE2 vor RE10 vor RE0100."""
    return [
        (0, int(teil), "") if teil.isdecimal() else (1, 0, teil)
        for teil in re.findall(r"\d{1,18}|\D+", norm(text))
    ]


def _kompakt(text: str) -> str:
    """Nummer ohne Trennzeichen und führende Nullen: „RE-0005“ und „re 5“ werden gleich."""
    return re.sub(r"(?<!\d)0+(?=\d)", "", re.sub(r"[^a-z0-9]+", "", norm(text)))


def suche(zeilen: list[Zeile], text: str) -> list[Zeile]:
    text = " ".join((text or "").strip()[:MAX_ZEICHEN].split()[:MAX_WOERTER])
    if not text:
        return zeilen
    woerter = [w for w in norm(text).split() if w]
    nummer = _kompakt(text)
    bereich = _betragsbereich(text)

    def passt(z: Zeile) -> bool:
        if bereich and bereich[0] <= abs(z.betrag_cent) <= bereich[1]:
            return True
        if nummer and any(c.isdigit() for c in nummer) and nummer in _kompakt(z.nummer):
            return True
        alles = norm(" ".join((z.partner, z.nummer, z.kategorie, *z.weitere)))
        return bool(woerter) and all(w in alles for w in woerter)

    return [z for z in zeilen if passt(z)]


def sortiere(zeilen: list[Zeile], nach: str, richtung: str) -> list[Zeile]:
    """Leere Werte stehen immer am Ende, egal in welcher Richtung."""
    if nach not in SORTIERUNGEN:
        return zeilen

    def wert(z: Zeile):
        w = getattr(z, "betrag_cent" if nach == "betrag" else nach)
        return natuerlich(w) if isinstance(w, str) else w

    gefuellt = [z for z in zeilen if getattr(z, nach, True) not in (None, "")]
    leer = [z for z in zeilen if getattr(z, nach, True) in (None, "")]
    return sorted(gefuellt, key=wert, reverse=richtung == "ab") + leer


def lies_ansicht(argumente, erlaubt: tuple[str, ...], standard: str = "datum") -> dict:
    """Suche und Sortierung aus der Adresse. Unbekanntes fällt auf den Standard zurück."""
    nach = argumente.get("sort", "")
    nach = nach if nach in erlaubt else standard
    richtung = argumente.get("richtung", "")
    if richtung not in ("auf", "ab"):
        richtung = "ab" if nach in ABSTEIGEND else "auf"
    return {"suche": argumente.get("q", "")[:MAX_ZEICHEN], "sort": nach, "richtung": richtung}


def anwenden(zeilen: list[Zeile], ansicht: dict) -> list[Zeile]:
    return sortiere(suche(zeilen, ansicht["suche"]), ansicht["sort"], ansicht["richtung"])


def naechste_richtung(ansicht: dict, nach: str) -> str:
    """Klick auf die Spalte, nach der schon sortiert ist, dreht die Richtung um."""
    if ansicht["sort"] == nach:
        return "auf" if ansicht["richtung"] == "ab" else "ab"
    return "ab" if nach in ABSTEIGEND else "auf"
