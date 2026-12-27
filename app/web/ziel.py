"""Weiterleitungen nur auf Seiten dieser App.

Adressen aus Anfragen (next, zurueck) dürfen nie auf fremde Server führen, sonst landet jemand
nach der echten Anmeldung auf einer nachgebauten Seite. Erlaubt ist nur ein Pfad, der mit genau
einem „/“ beginnt. Steuer- und Leerzeichen sind verboten: Browser und Werkzeug entfernen Tab und
Zeilenumbruch, aus „/<Tab>/boese.example“ würde sonst „//boese.example“.
"""

from urllib.parse import urlsplit

MAX_LAENGE = 2000


def ist_sicherer_pfad(ziel: str | None) -> bool:
    if not isinstance(ziel, str) or not ziel or len(ziel) > MAX_LAENGE:
        return False
    if not ziel.startswith("/") or ziel.startswith("//"):
        return False
    if any(z == "\\" or z.isspace() or ord(z) < 0x20 or ord(z) == 0x7F for z in ziel):
        return False
    try:
        teile = urlsplit(ziel)
    except ValueError:
        return False
    return not teile.scheme and not teile.netloc


def sicherer_pfad(ziel: str | None, sonst: str) -> str:
    return ziel if ist_sicherer_pfad(ziel) else sonst
