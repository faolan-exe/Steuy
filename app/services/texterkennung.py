"""Texterkennung (OCR) für Belegfotos und gescannte PDFs, lokal mit Tesseract.

Ohne installiertes Tesseract liefert die Erkennung einfach keinen Text. Der Rest von
steuy funktioniert dann unverändert, nur ohne Vorschläge für Fotos und Scans.
"""

import io
import math
import shutil
import threading
from functools import cache

import pypdfium2
import pytesseract
from flask import current_app
from PIL import Image, ImageOps

MAX_SEITEN = 3
MAX_KANTE = 3000  # Pixel, größere Fotos werden verkleinert
# Bilder, die entpackt mehr brauchen, gar nicht erst entpacken (Schutz vor Speicherbomben).
# Gerechnet wird in Bytes (Pixel mal Farbkanäle): 120 MB reichen für ein Farbfoto mit 40 MP.
MAX_SPEICHER = 120 * 1024 * 1024
ZEITLIMIT = 30  # Sekunden je Seite


def verfuegbar() -> bool:
    return (
        bool(current_app.config.get("TEXTERKENNUNG", True))
        and shutil.which(pytesseract.pytesseract.tesseract_cmd) is not None
    )


@cache
def _sprachen() -> str:
    vorhanden = set(pytesseract.get_languages(config=""))
    gewuenscht = [s for s in ("deu", "eng") if s in vorhanden]
    return "+".join(gewuenscht) or "eng"


def _vorbereiten(bild: Image.Image) -> Image.Image:
    # Erst Graustufen, dann drehen: So entsteht keine zweite Kopie in voller Farbtiefe
    bild = bild.convert("L")
    ImageOps.exif_transpose(bild, in_place=True)  # Handyfotos richtig drehen
    if max(bild.size) > MAX_KANTE:
        bild.thumbnail((MAX_KANTE, MAX_KANTE))
    return bild


def _ocr(bild: Image.Image) -> str:
    return pytesseract.image_to_string(_vorbereiten(bild), lang=_sprachen(), timeout=ZEITLIMIT)


def _oeffne_bild(inhalt: bytes) -> Image.Image | None:
    """Öffnet ein Bild, ohne es schon zu entpacken, und prüft, wie viel Speicher das Entpacken
    bräuchte. Die Maße stehen im Dateikopf: Ein kleines Bild mit riesigen Maßen bräuchte sonst
    Gigabytes."""
    bild = Image.open(io.BytesIO(inhalt))
    kanaele = max(len(bild.getbands()), 1)
    voll = bild.size[0] * bild.size[1]
    # Progressive JPEGs brauchen beim Entpacken Platz für das ganze Bild in voller Größe,
    # auch wenn sie verkleinert geladen werden
    progressiv = bild.info.get("progressive") or bild.info.get("progression")
    if progressiv and voll * kanaele * 2 > MAX_SPEICHER:
        current_app.logger.warning("Texterkennung: Bild mit %s×%s zu groß", *bild.size)
        return None
    # JPEG kann gleich verkleinert entpackt werden, das spart bei großen Handyfotos viel Speicher
    bild.draft("L", (MAX_KANTE, MAX_KANTE))
    breite, hoehe = bild.size
    if breite * hoehe * max(len(bild.getbands()), 1) > MAX_SPEICHER:
        current_app.logger.warning("Texterkennung: Bild mit %s×%s zu groß", breite, hoehe)
        return None
    return bild


def massstab(breite_pt: float, hoehe_pt: float) -> float:
    """300 dpi, aber nie mehr als MAX_KANTE Pixel: Eine PDF-Seite darf ihre Größe frei angeben,
    und der Speicher für das Bild wächst mit Breite mal Höhe."""
    if not (math.isfinite(breite_pt) and math.isfinite(hoehe_pt)):
        return 0.0
    kante = max(breite_pt, hoehe_pt)
    if kante <= 0:
        return 0.0
    return min(300 / 72, MAX_KANTE / kante)


# Immer nur eine Erkennung zur selben Zeit je Prozess: Sie braucht viel Speicher, und die
# PDF-Bibliothek (PDFium) darf nicht aus zwei Threads zugleich benutzt werden.
_EINZELN = threading.Lock()


def erkenne(mime: str, inhalt: bytes) -> str | None:
    if not verfuegbar():
        return None
    with _EINZELN:
        return _erkenne(mime, inhalt)


def _erkenne(mime: str, inhalt: bytes) -> str | None:
    try:
        if mime.startswith("image/"):
            bild = _oeffne_bild(inhalt)
            if bild is None:
                return None
            text = _ocr(bild)
        elif mime == "application/pdf":
            pdf = pypdfium2.PdfDocument(inhalt)
            seiten = []
            for i in range(min(len(pdf), MAX_SEITEN)):
                seite = pdf[i]
                faktor = massstab(*seite.get_size())
                if faktor <= 0:
                    continue
                seiten.append(_ocr(seite.render(scale=faktor).to_pil()))
            text = "\n".join(seiten)
        else:
            return None
    except Exception:
        # Die Erkennung ist nur ein Vorschlag. Eine kaputte oder präparierte Datei darf den
        # Upload nie abbrechen (auch nicht mit MemoryError oder einer Pillow-Bombenwarnung).
        current_app.logger.warning("Texterkennung fehlgeschlagen", exc_info=True)
        return None
    text = text.strip()
    return text or None
