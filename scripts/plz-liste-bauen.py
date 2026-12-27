#!/usr/bin/env python3
"""Baut app/daten/plz.tsv aus den Postleitzahlen-Listen von GeoNames (CC BY 4.0).

Aufruf: python3 scripts/plz-liste-bauen.py ORDNER
Im Ordner liegen DE.txt, AT.txt und CH.txt aus https://download.geonames.org/export/zip/.

Die Listen enthalten auch Großempfänger (Firmen mit eigener Postleitzahl). Echte Orte haben
eine Genauigkeitsangabe in der letzten Spalte, Firmen nicht. Orte stehen je Postleitzahl so
sortiert, dass der wahrscheinlichste vorn steht: der, der die meisten Postleitzahlen hat.
"""

import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ZIEL = Path(__file__).parent.parent / "app" / "daten" / "plz.tsv"
LAENDER = ("DE", "AT", "CH")


def lies(datei: Path) -> dict[str, list[str]]:
    orte: dict[str, list[str]] = defaultdict(list)
    for zeile in datei.read_text(encoding="utf-8").splitlines():
        spalten = zeile.split("\t")
        plz, ort, genauigkeit = spalten[1], spalten[2].strip(), spalten[11].strip()
        ort = re.sub(r"\s+\d+$", "", ort)  # „Aarau 1“ ist nur ein Postamt
        ort = ort.split(",")[0].strip()  # „Graz,12.Bez.:Andritz“: Die Anschrift sagt nur Graz
        if genauigkeit and ort and ort not in orte[plz]:
            orte[plz].append(ort)
    return {p: o for p, o in orte.items() if o}


def main() -> None:
    quelle = Path(sys.argv[1])
    zeilen = []
    for land in LAENDER:
        orte = lies(quelle / f"{land}.txt")
        haeufig = Counter(o for liste in orte.values() for o in liste)
        for plz in sorted(orte):
            liste = sorted(orte[plz], key=lambda o: (-haeufig[o], orte[plz].index(o)))
            # Eindeutig: nur ein Ort, oder eine Stadt mit deutlich mehr Postleitzahlen als
            # die übrigen (21039 ist Hamburg, auch wenn Börnsen dieselbe hat)
            sicher = len(liste) == 1 or haeufig[liste[0]] >= 5 * haeufig[liste[1]]
            zeilen.append("\t".join((land, plz, "1" if sicher else "0", "|".join(liste))))
    ZIEL.parent.mkdir(exist_ok=True)
    ZIEL.write_text("\n".join(zeilen) + "\n", encoding="utf-8")
    print(f"{len(zeilen)} Postleitzahlen in {ZIEL}")


if __name__ == "__main__":
    main()
