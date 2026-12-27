"""Erste Seite eines Belegs als Bild, für die Vorschau neben den Listen.

Ein Bild statt der eingebetteten PDF-Ansicht des Browsers: Es ist sofort da, sieht in jedem
Browser gleich aus und braucht in der schmalen Spalte keine Bedienleiste.
"""

import io

import pypdfium2
from flask import current_app

from app.services.texterkennung import EINZELN, massstab

BREITE = 1000  # Pixel, reicht für die Spalte auch auf hochauflösenden Bildschirmen
MAX_HOEHE = 2000
WARTEZEIT = 5  # Sekunden, falls gerade eine Texterkennung die PDF-Bibliothek belegt


def erste_seite(pdf: bytes) -> bytes | None:
    """Erste Seite als PNG. None, wenn sie sich (gerade) nicht zeichnen lässt."""
    if not EINZELN.acquire(timeout=WARTEZEIT):
        return None
    try:
        dokument = pypdfium2.PdfDocument(pdf)
        try:
            seite = dokument[0]
            breite, hoehe = seite.get_size()
            # massstab() fängt unsinnige Seitengrößen ab: Die Datei gibt sie frei an
            faktor = massstab(breite, hoehe)
            if faktor <= 0:
                return None
            faktor = min(faktor, BREITE / breite, MAX_HOEHE / hoehe)
            bild = seite.render(scale=faktor).to_pil()
        finally:
            dokument.close()
        ausgabe = io.BytesIO()
        bild.save(ausgabe, "PNG")
        return ausgabe.getvalue()
    except Exception:
        # Die Vorschau ist nur eine Hilfe, eine kaputte Datei darf die Seite nicht stören
        current_app.logger.warning("Vorschaubild fehlgeschlagen", exc_info=True)
        return None
    finally:
        EINZELN.release()
