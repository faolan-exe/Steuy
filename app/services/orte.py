"""Ort zur Postleitzahl, aus einer mitgelieferten Liste (keine Abfrage ins Internet).

Die Liste (app/daten/plz.tsv) stammt von GeoNames, Lizenz CC BY 4.0, gebaut mit
scripts/plz-liste-bauen.py. Vor ihr zählen die eigenen Kontakte und die eigene Firma: Dort steht
der Ort so, wie er wirklich auf Briefen steht („Mühlheim am Main“ statt „Mühlheim“).
"""

from collections import Counter
from functools import lru_cache
from pathlib import Path

from sqlalchemy import select

from app.extensions import db
from app.models import Kontakt
from app.services.einrichtung import aktuelles_gewerbe

DATEI = Path(__file__).parent.parent / "daten" / "plz.tsv"
MAX_ORTE = 12
LAENDER = {
    "deutschland": "DE",
    "de": "DE",
    "germany": "DE",
    "österreich": "AT",
    "oesterreich": "AT",
    "at": "AT",
    "austria": "AT",
    "schweiz": "CH",
    "ch": "CH",
    "switzerland": "CH",
}
STELLEN = {"DE": 5, "AT": 4, "CH": 4}


@lru_cache(maxsize=1)
def _liste() -> dict[tuple[str, str], tuple[bool, tuple[str, ...]]]:
    liste = {}
    for zeile in DATEI.read_text(encoding="utf-8").splitlines():
        land, plz, sicher, orte = zeile.split("\t")
        liste[(land, plz)] = (sicher == "1", tuple(orte.split("|")))
    return liste


def _eigene(plz: str) -> list[str]:
    """Orte zu dieser Postleitzahl aus Kontakten und Firmendaten, der häufigste zuerst."""
    gezaehlt = Counter(
        ort.strip()
        for ort in db.session.execute(
            select(Kontakt.ort).where(Kontakt.plz == plz, Kontakt.ort.is_not(None))
        ).scalars()
        if ort.strip()
    )
    gewerbe = aktuelles_gewerbe()
    if gewerbe and gewerbe.plz == plz and gewerbe.ort:
        gezaehlt[gewerbe.ort] += 1
    return [ort for ort, _ in gezaehlt.most_common()]


def orte_zur_plz(plz: str, land: str = "", eigene: bool = True) -> dict:
    """{"ort": eindeutiger Ort oder None, "orte": alle Möglichkeiten}.

    Haben mehrere Orte dieselbe Postleitzahl und keiner sticht heraus, bleibt „ort“ leer:
    Ein still falsch eingetragener Ort fällt auf der Rechnung niemandem auf."""
    plz = (plz or "").strip()
    kuerzel = LAENDER.get((land or "").strip().casefold() or "deutschland")
    if not kuerzel or not plz.isdigit() or not plz.isascii() or len(plz) != STELLEN[kuerzel]:
        return {"ort": None, "orte": []}
    sicher, orte = _liste().get((kuerzel, plz), (False, ()))
    bekannt = _eigene(plz) if eigene else []
    # Steht zur Postleitzahl schon genau ein Ort in den Kontakten, ist er es fast sicher
    ort = bekannt[0] if len(bekannt) == 1 else (orte[0] if sicher and not bekannt else None)
    alle = list(dict.fromkeys([*bekannt, *orte]))[:MAX_ORTE]
    return {"ort": ort, "orte": alle}
