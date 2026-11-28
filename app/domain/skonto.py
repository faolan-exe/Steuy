"""Skonto: Nachlass für schnelle Zahlung (docs/domain/zahlungen-und-pruefung.md).

Skonto mindert das Entgelt. In der EÜR zählt nur das Geld, das wirklich eingeht (§ 11 EStG),
das abgezogene Skonto ist also keine Einnahme und keine Ausgabe. Es schließt nur den offenen
Rest der Rechnung.
"""

from datetime import date, timedelta

from app.domain.geld import cent_zu_euro
from app.domain.rechnung import _kaufmaennisch

MAX_SKONTO_BP = 9999  # unter 100 %


class SkontoUngueltig(ValueError):
    def __init__(self, text: str, feld: str = "skonto_prozent"):
        super().__init__(text)
        self.feld = feld


def skontobetrag(summe_cent: int, skonto_bp: int) -> int:
    """2 % von 100,00 € → 200 Cent, halbe Cent kaufmännisch gerundet."""
    if skonto_bp <= 0 or summe_cent <= 0:
        return 0
    return _kaufmaennisch(summe_cent * skonto_bp, 10000)


def skontofrist(rechnungsdatum: date, skonto_tage: int) -> date:
    return rechnungsdatum + timedelta(days=skonto_tage)


def prozent_text(skonto_bp: int) -> str:
    """200 → „2“, 250 → „2,5“, 275 → „2,75“."""
    ganz, rest = divmod(skonto_bp, 100)
    if not rest:
        return str(ganz)
    return f"{ganz},{rest:02d}".rstrip("0")


def pruefe_skonto(skonto_bp: int, skonto_tage: int | None, zahlungsziel_tage: int) -> None:
    if not skonto_bp and not skonto_tage:
        return
    if not skonto_bp:
        raise SkontoUngueltig("Bitte auch angeben, wie viel Prozent Skonto es gibt.")
    if not 0 < skonto_bp <= MAX_SKONTO_BP:
        raise SkontoUngueltig("Das Skonto muss über 0 und unter 100 % liegen.")
    if not skonto_tage:
        raise SkontoUngueltig(
            "Bitte angeben, innerhalb wie vieler Tage das Skonto gilt.", "skonto_tage"
        )
    if not 0 < skonto_tage <= 365:
        raise SkontoUngueltig(
            "Die Skontofrist muss zwischen 1 und 365 Tagen liegen.", "skonto_tage"
        )
    if skonto_tage >= zahlungsziel_tage:
        raise SkontoUngueltig(
            f"Die Skontofrist muss kürzer sein als das Zahlungsziel ({zahlungsziel_tage} Tage).",
            "skonto_tage",
        )


def satz_fuer_rechnung(summe_cent: int, skonto_bp: int, frist: date) -> str:
    """Der Satz auf der Rechnung, z. B. „Bei Zahlung bis zum 12.12.2026 gewähren wir 2 %
    Skonto (2,00 €). Zu zahlen sind dann 98,00 €.“"""
    betrag = skontobetrag(summe_cent, skonto_bp)
    return (
        f"Bei Zahlung bis zum {frist:%d.%m.%Y} gewähren wir {prozent_text(skonto_bp)} % Skonto "
        f"({cent_zu_euro(betrag)}). Zu zahlen sind dann {cent_zu_euro(summe_cent - betrag)}."
    )


def xrechnung_zeile(skonto_tage: int, skonto_bp: int) -> str:
    """Skonto in der E-Rechnung (Zahlungsbedingungen, BT-20) im Format der XRechnung,
    z. B. „#SKONTO#TAGE=14#PROZENT=2.00#“. Die Zeile muss mit einem Zeilenumbruch enden."""
    ganz, rest = divmod(skonto_bp, 100)
    return f"#SKONTO#TAGE={skonto_tage}#PROZENT={ganz}.{rest:02d}#\n"
