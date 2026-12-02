"""Beleg-Export aus Lexware („Belege (alle Belege zum Archivieren)“) lesen.

Das ZIP enthält je Beleg eine Datei `JJJJ-MM-TT_Einnahme|Ausgabe_<Nummer>_<Partner>.pdf`. Ein
„/“ in der Nummer steht als „+“ im Namen. Gebraucht wird es für Rechnungen, die nur im Journal
stehen (meist aus dem Vorjahr): Der Dateiname nennt ihr Rechnungsdatum, die Datei ist der Beleg.
Gelesen wird nur das Verzeichnis, eine Datei erst, wenn sie gebraucht wird.
"""

import io
import re
import zipfile
from dataclasses import dataclass
from datetime import date

from app.domain.lexware_journal import normalisiere_nummer

MAX_DATEI = 20 * 1024 * 1024
_NAME = re.compile(
    r"^(\d{4}-\d{2}-\d{2})_(Einnahme|Ausgabe)_([^_]+)_.*\.(pdf|png|jpe?g|xml)$", re.IGNORECASE
)


@dataclass(frozen=True)
class ExportBeleg:
    art: str
    datum: date
    nummer: str
    dateiname: str  # im ZIP


def _eintrag(dateiname: str) -> ExportBeleg | None:
    treffer = _NAME.match(dateiname.rsplit("/", 1)[-1])
    if not treffer:
        return None
    try:
        datum = date.fromisoformat(treffer.group(1))
    except ValueError:
        return None
    return ExportBeleg(
        art="einnahme" if treffer.group(2).lower() == "einnahme" else "ausgabe",
        datum=datum,
        nummer=treffer.group(3).replace("+", "/"),
        dateiname=dateiname,
    )


def ist_beleg_export(inhalt: bytes) -> bool:
    """Ein ZIP, in dem die meisten Dateien so benannt sind und kein DATEV-Verzeichnis liegt."""
    try:
        with zipfile.ZipFile(io.BytesIO(inhalt)) as archiv:
            namen = [i.filename for i in archiv.infolist() if not i.is_dir()]
    except zipfile.BadZipFile:
        return False
    if not namen or "document.xml" in namen:
        return False
    passend = sum(1 for n in namen if _eintrag(n))
    return passend * 2 > len(namen)


class BelegExport:
    """Nachschlagen nach Art und Belegnummer über ein oder mehrere Beleg-Export-ZIPs."""

    def __init__(self, archive: list[bytes] | None = None) -> None:
        self._index: dict[tuple[str, str], list[tuple[ExportBeleg, bytes]]] = {}
        for inhalt in archive or []:
            with zipfile.ZipFile(io.BytesIO(inhalt)) as archiv:
                for info in archiv.infolist():
                    eintrag = _eintrag(info.filename)
                    if eintrag and not info.is_dir() and info.file_size <= MAX_DATEI:
                        schluessel = (eintrag.art, normalisiere_nummer(eintrag.nummer))
                        self._index.setdefault(schluessel, []).append((eintrag, inhalt))

    def finde(self, art: str, nummer: str | None) -> tuple[ExportBeleg, bytes] | None:
        """Beleg und Dateiinhalt, wenn die Nummer genau einmal vorkommt."""
        treffer = self._index.get((art, normalisiere_nummer(nummer)), []) if nummer else []
        if len(treffer) != 1:
            return None
        eintrag, inhalt = treffer[0]
        with zipfile.ZipFile(io.BytesIO(inhalt)) as archiv:
            return eintrag, archiv.read(eintrag.dateiname)
