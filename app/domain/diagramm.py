"""Kurven für die Übersicht im Dashboard: Einnahmen und Ausgaben je Monat als SVG.

Gerundete Kurven, die nie über die Werte hinausschießen (monotone kubische Interpolation nach
Fritsch und Carlson): Zwischen zwei Monaten mit 0 € bleibt die Linie auf 0 €.
"""

from dataclasses import dataclass

MONATE = ("Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez")
BREITE, HOEHE = 720, 300
LINKS, RECHTS, OBEN, UNTEN = 74, 18, 14, 34


@dataclass(frozen=True)
class Diagramm:
    striche: list[tuple[float, str]]  # Höhe und Beschriftung der Hilfslinien
    monate: list[dict]  # je Monat: x, Name, Werte und Höhen der Punkte
    linien: dict[str, str]
    flaechen: dict[str, str]
    null: float  # Höhe der Nulllinie


def schritt(spanne: int, ziel: int = 5) -> int:
    """Runder Abstand der Hilfslinien in Cent (1, 2, 2,5 oder 5 mal Zehnerpotenz)."""
    roh = max(spanne, 1) / ziel
    zehner = 100  # nie feiner als 1 €
    while zehner * 10 <= roh:
        zehner *= 10
    for faktor in (1, 2, 2.5, 5, 10):
        if zehner * faktor >= roh and (zehner > 100 or faktor != 2.5):
            return int(zehner * faktor)
    return zehner * 10


def _steigungen(ys: list[float], abstand: float) -> list[float]:
    d = [(b - a) / abstand for a, b in zip(ys, ys[1:], strict=False)]
    m = [d[0], *((a + b) / 2 if a * b > 0 else 0.0 for a, b in zip(d, d[1:], strict=False)), d[-1]]
    for i, sekante in enumerate(d):
        if sekante == 0:
            m[i] = m[i + 1] = 0.0
            continue
        a, b = m[i] / sekante, m[i + 1] / sekante
        laenge = (a * a + b * b) ** 0.5
        if laenge > 3:
            m[i], m[i + 1] = 3 * a / laenge * sekante, 3 * b / laenge * sekante
    return m


def kurve(xs: list[float], ys: list[float]) -> str:
    if len(xs) == 1:
        return f"M{xs[0]:.1f},{ys[0]:.1f}"
    abstand = xs[1] - xs[0]
    m = _steigungen(ys, abstand)
    teile = [f"M{xs[0]:.1f},{ys[0]:.1f}"]
    for i in range(len(xs) - 1):
        teile.append(
            f"C{xs[i] + abstand / 3:.1f},{ys[i] + m[i] * abstand / 3:.1f} "
            f"{xs[i + 1] - abstand / 3:.1f},{ys[i + 1] - m[i + 1] * abstand / 3:.1f} "
            f"{xs[i + 1]:.1f},{ys[i + 1]:.1f}"
        )
    return "".join(teile)


def _ganze_euro(cent: int) -> str:
    vorzeichen = "-" if cent < 0 else ""
    return vorzeichen + f"{abs(cent) // 100:,}".replace(",", ".") + " €"


def baue(einnahmen: list[int], ausgaben: list[int], bis_monat: int = 12) -> Diagramm | None:
    """Zwölf Monatswerte in Cent. `bis_monat`: Im laufenden Jahr enden die Kurven beim aktuellen
    Monat, statt für die Monate danach auf 0 € zu fallen. Werte dahinter zählen trotzdem."""
    if not any(einnahmen) and not any(ausgaben):
        return None
    letzter = max(i for i in range(12) if einnahmen[i] or ausgaben[i]) + 1
    bis = min(12, max(bis_monat, letzter, 1))
    hoch, tief = max(*einnahmen, *ausgaben, 0), min(*einnahmen, *ausgaben, 0)
    weite = schritt(hoch - tief)
    oben = -(-hoch // weite) * weite
    unten = tief // weite * weite
    flaeche_h = HOEHE - OBEN - UNTEN

    def y(cent: int) -> float:
        return OBEN + (oben - cent) / (oben - unten) * flaeche_h

    abstand = (BREITE - LINKS - RECHTS) / 11
    xs = [LINKS + i * abstand for i in range(12)]
    monate = [
        {
            "x": round(xs[i], 1),
            "name": MONATE[i],
            "sichtbar": i < bis,
            "einnahmen": einnahmen[i],
            "ausgaben": ausgaben[i],
            "y_einnahmen": round(y(einnahmen[i]), 1),
            "y_ausgaben": round(y(ausgaben[i]), 1),
        }
        for i in range(12)
    ]
    linien, flaechen = {}, {}
    for name, werte in (("einnahmen", einnahmen), ("ausgaben", ausgaben)):
        linien[name] = kurve(xs[:bis], [y(w) for w in werte[:bis]])
        flaechen[name] = f"{linien[name]}L{xs[bis - 1]:.1f},{y(0):.1f}L{xs[0]:.1f},{y(0):.1f}Z"
    striche = [(round(y(c), 1), _ganze_euro(c)) for c in range(oben, unten - 1, -weite)]
    return Diagramm(striche, monate, linien, flaechen, round(y(0), 1))
