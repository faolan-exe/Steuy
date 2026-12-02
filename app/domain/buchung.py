"""Regeln für Einnahmen und Ausgaben (docs/domain/euer.md)."""


def betrieblicher_anteil(betrag_cent: int, prozent: int) -> int:
    """Betrieblicher Teil eines Betrags, kaufmännisch auf Cent gerundet."""
    if not 0 <= prozent <= 100:
        raise ValueError("Der betriebliche Anteil liegt zwischen 0 und 100 %.")
    zaehler = betrag_cent * prozent
    vorzeichen = -1 if zaehler < 0 else 1
    ganz, rest = divmod(abs(zaehler), 100)
    if 2 * rest >= 100:
        ganz += 1
    return vorzeichen * ganz


def anteile_je_zahlung(betraege: list[int], prozent: int) -> list[int]:
    """Betrieblicher Anteil je Zahlung eines Belegs, in Zahlungsreihenfolge.

    Gerundet wird auf die bis dahin gezahlte Summe, nicht je Zahlung. So ergeben Teilzahlungen
    zusammen genau den Anteil am Gesamtbetrag: 70 % von 10,05 € + 10,05 € sind 14,07 €, nicht
    7,04 € + 7,04 € = 14,08 €."""
    anteile, summe, bisher = [], 0, 0
    for betrag in betraege:
        summe += betrag
        jetzt = betrieblicher_anteil(summe, prozent)
        anteile.append(jetzt - bisher)
        bisher = jetzt
    return anteile
