"""Zahlungen aus dem Lexware-Betriebsprüferexport (GDPdU/IDEA) lesen.

Das ZIP „Betriebsprüferexport“ enthält das Buchungsjournal (`Export_Journal.csv`) und den
Kontenplan (`Export_Kontenplan.csv`). Eine Zeile des Journals bucht `KONTO_NR` im Soll gegen
`GKTO_NR` im Haben. Eine Zahlung ist eine Buchung zwischen einem Finanzkonto (Bank, Kasse,
Verrechnungskonto) und einem Kunden- (Debitor) oder Lieferantenkonto (Kreditor). Ihr Buchungsdatum
ist das Zahlungsdatum, das auch Lexware für die EÜR nimmt. Gelesen wird nur, nichts entpackt.
"""

import csv
import io
import zipfile
from dataclasses import dataclass
from datetime import date, datetime

from app.domain.geld import GeldFormatFehler, euro_zu_cent

JOURNAL = "Export_Journal.csv"
KONTENPLAN = "Export_Kontenplan.csv"
MAX_GROESSE = 20 * 1024 * 1024


class JournalUngueltig(ValueError):
    pass


@dataclass(frozen=True)
class JournalZahlung:
    art: str  # "einnahme" (vom Kunden) oder "ausgabe" (an den Lieferanten)
    datum: date  # Buchungsdatum der Zahlung
    betrag_cent: int
    belegnummer: str | None
    belegdatum: date | None
    partner_konto: str
    partner: str | None
    zeile: int  # Zeile im Journal, für Meldungen

    @property
    def bezeichnung(self) -> str:
        return f"{self.datum:%d.%m.%Y} {self.belegnummer or 'ohne Nummer'}"


def ist_journal(inhalt: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(inhalt)) as archiv:
            namen = {i.filename.rsplit("/", 1)[-1] for i in archiv.infolist()}
    except zipfile.BadZipFile:
        return False
    return JOURNAL in namen and KONTENPLAN in namen


def _datum(wert: str) -> date | None:
    try:
        return datetime.strptime(wert.strip(), "%d.%m.%Y").date()
    except ValueError:
        return None


def _lies_csv(archiv: zipfile.ZipFile, name: str) -> list[dict[str, str]]:
    info = next((i for i in archiv.infolist() if i.filename.rsplit("/", 1)[-1] == name), None)
    if info is None:
        raise JournalUngueltig(f"{name} fehlt im Archiv.")
    if info.file_size > MAX_GROESSE:
        raise JournalUngueltig(f"{name} ist zu groß.")
    roh = archiv.read(info)
    try:
        text = roh.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = roh.decode("cp1252")
    return list(csv.DictReader(io.StringIO(text), delimiter=";"))


def normalisiere_nummer(nummer: str | None) -> str:
    """Lexware schreibt dieselbe Belegnummer je nach Export mit Leerzeichen oder Bindestrich
    („4711/Seite 1“ und „4711/Seite-1“). Verglichen werden nur Buchstaben und Ziffern."""
    return "".join(z for z in (nummer or "").lower() if z.isalnum())


def lies_zahlungen(inhalt: bytes) -> tuple[list[JournalZahlung], list[str]]:
    """Gibt (Zahlungen, Probleme) zurück. Zeilen, die steuy nicht abbilden kann (Rückzahlungen,
    unlesbare Beträge), werden gemeldet, nicht übergangen.

    Storniert Lexware eine Zahlung, steht sie mit negativem Betrag noch einmal im Journal. Beide
    heben sich auf und werden nicht übernommen."""
    try:
        archiv = zipfile.ZipFile(io.BytesIO(inhalt))
    except zipfile.BadZipFile as fehler:
        raise JournalUngueltig("Das ist keine ZIP-Datei.") from fehler
    with archiv:
        konten = {
            z.get("KONTO_NR", "").strip(): z.get("KONTO_GRP", "").strip()
            for z in _lies_csv(archiv, KONTENPLAN)
        }
        zeilen = _lies_csv(archiv, JOURNAL)
    pflicht = {"KONTO_NR", "GKTO_NR", "BU_DAT", "SOLL", "BELEG_NR", "BELEG_DAT", "KONTO_BEZ"}
    if zeilen and not pflicht <= set(zeilen[0]):
        raise JournalUngueltig("Das Journal hat nicht die erwarteten Spalten.")

    zahlungen, probleme = [], []
    for nr, z in enumerate(zeilen, start=2):
        soll, haben = z["KONTO_NR"].strip(), z["GKTO_NR"].strip()
        gruppen = (konten.get(soll), konten.get(haben))
        if gruppen == ("Finanzkonto", "Debitor"):
            art, partner_konto, partner = "einnahme", haben, z.get("GKTO_BEZ")
        elif gruppen == ("Kreditor", "Finanzkonto"):
            art, partner_konto, partner = "ausgabe", soll, z["KONTO_BEZ"]
        elif gruppen in (("Debitor", "Finanzkonto"), ("Finanzkonto", "Kreditor")):
            probleme.append(
                f"Journalzeile {nr} ({z['BU_DAT']} {z['BELEG_NR'] or 'ohne Nummer'}): "
                "Rückzahlung, bitte von Hand erfassen."
            )
            continue
        else:
            continue
        datum = _datum(z["BU_DAT"])
        try:
            betrag = euro_zu_cent(z["SOLL"])
        except GeldFormatFehler:
            betrag = None
        if datum is None or not betrag:
            probleme.append(
                f"Journalzeile {nr} ({z['BU_DAT']} {z['BELEG_NR'] or 'ohne Nummer'}): "
                "Datum oder Betrag nicht lesbar, bitte von Hand prüfen."
            )
            continue
        zahlung = JournalZahlung(
            art=art,
            datum=datum,
            betrag_cent=abs(betrag),
            belegnummer=(z["BELEG_NR"] or "").strip() or None,
            belegdatum=_datum(z["BELEG_DAT"]),
            partner_konto=partner_konto,
            partner=(partner or "").strip() or None,
            zeile=nr,
        )
        if betrag > 0:
            zahlungen.append(zahlung)
            continue
        gegen = _storno_ziel(zahlungen, zahlung)
        if gegen is None:
            probleme.append(
                f"Journalzeile {nr} ({z['BU_DAT']} {z['BELEG_NR'] or 'ohne Nummer'}): "
                "Storno einer Zahlung ohne passende Zahlung, bitte von Hand prüfen."
            )
        else:
            zahlungen.remove(gegen)
    return zahlungen, probleme


def _storno_ziel(zahlungen: list[JournalZahlung], storno: JournalZahlung) -> JournalZahlung | None:
    """Die jüngste frühere Zahlung mit gleicher Art, Nummer, Partner und Betrag."""
    for zahlung in reversed(zahlungen):
        if (
            zahlung.art == storno.art
            and normalisiere_nummer(zahlung.belegnummer) == normalisiere_nummer(storno.belegnummer)
            and zahlung.partner_konto == storno.partner_konto
            and zahlung.betrag_cent == storno.betrag_cent
            and zahlung.datum <= storno.datum
        ):
            return zahlung
    return None
