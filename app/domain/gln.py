"""GLN (Global Location Number): 13 Ziffern, die letzte ist die Prüfziffer (GS1, Modulo 10)."""

import re


class GlnFehler(ValueError):
    pass


def pruefe_gln(text: str) -> str:
    """Gibt die 13 Ziffern ohne Leerzeichen zurück oder wirft GlnFehler."""
    gln = re.sub(r"\s", "", text or "")
    if not re.fullmatch(r"[0-9]{13}", gln):
        raise GlnFehler("Eine GLN hat genau 13 Ziffern.")
    summe = sum(int(z) * (3 if i % 2 else 1) for i, z in enumerate(gln[:12]))
    if (10 - summe % 10) % 10 != int(gln[12]):
        raise GlnFehler("Die GLN ist ungültig (Prüfziffer stimmt nicht). Bitte Tippfehler prüfen.")
    return gln
