"""Dateinamen für Downloads sicher in die Kopfzeile schreiben.

Titel und Bezeichnungen sind freier Text. Mit einem Anführungszeichen ließe sich die Kopfzeile
umbauen, mit Umlauten oder Sonderzeichen (–, „, €) wäre sie ungültig und die Seite stürzte ab.
Deshalb: ein schlichter Name ohne Sonderzeichen für alte Programme, dazu der echte Name
maskiert nach RFC 6266.
"""

import re
import unicodedata
from urllib.parse import quote

_UMLAUTE = str.maketrans(
    {"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"}
)


MAX_LAENGE = 150


def sauberer_name(name: str, ersatz: str = "datei") -> str:
    """Ohne Steuerzeichen, Anführungszeichen und Pfadtrenner, höchstens 150 Zeichen."""
    # Verbotene und unsichtbare Zeichen werden zu Bindestrichen (aus „2026/0042“ wird
    # „2026-0042“, nicht „20260042“). Zeichen, die die Leserichtung umdrehen, fallen weg.
    sauber = "".join(
        "-" if (z in '"\\/:;<>|?*' or z.isspace()) else z
        for z in (name or "")
        if z.isprintable() or z.isspace()
    )
    sauber = re.sub(r"-{2,}", "-", sauber).strip(".-")
    if len(sauber) > MAX_LAENGE:
        # Kürzen, aber die Endung behalten: Ohne „.pdf“ weiß der Rechner nicht, was es ist
        stamm, punkt, endung = sauber.rpartition(".")
        if punkt and 0 < len(endung) <= 5 and endung.isalnum():
            sauber = stamm[: MAX_LAENGE - len(endung) - 1].rstrip(".-") + "." + endung
        else:
            sauber = sauber[:MAX_LAENGE]
    return sauber or ersatz


def kopfzeile(name: str, herunterladen: bool = False) -> str:
    sauber = sauberer_name(name)
    schlicht = unicodedata.normalize("NFKD", sauber.translate(_UMLAUTE))
    schlicht = re.sub(r"[^A-Za-z0-9._-]+", "-", schlicht.encode("ascii", "ignore").decode())
    schlicht = schlicht.strip("-") or "datei"
    art = "attachment" if herunterladen else "inline"
    return f"{art}; filename=\"{schlicht}\"; filename*=UTF-8''{quote(sauber, safe='')}"
