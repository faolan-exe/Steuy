import io
import shutil

import pytest
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import select

from app.models import Beleg
from app.services import texterkennung

ohne_tesseract = pytest.mark.skipif(
    shutil.which("tesseract") is None, reason="Tesseract ist nicht installiert"
)

BELEG = [
    "Muster Baumarkt GmbH",
    "Rechnung Nr. 2026-555",
    "Datum: 14.10.2026",
    "Schrauben        12,40",
    "Gesamtbetrag     23,80 EUR",
]


def belegfoto(format="PNG") -> bytes:
    bild = Image.new("RGB", (1400, 700), "white")
    zeichnen = ImageDraw.Draw(bild)
    schrift = ImageFont.load_default(size=48)
    for i, zeile in enumerate(BELEG):
        zeichnen.text((60, 60 + i * 110), zeile, fill="black", font=schrift)
    puffer = io.BytesIO()
    bild.save(puffer, format=format)
    return puffer.getvalue()


def scan_pdf() -> bytes:
    puffer = io.BytesIO()
    Image.open(io.BytesIO(belegfoto())).save(puffer, format="PDF", resolution=150)
    return puffer.getvalue()


@ohne_tesseract
@pytest.mark.parametrize(
    ("mime", "inhalt"),
    [
        ("image/png", belegfoto),
        ("image/jpeg", lambda: belegfoto("JPEG")),
        ("application/pdf", scan_pdf),
    ],
)
def test_foto_und_scan(app, mime, inhalt):
    with app.app_context():
        text = texterkennung.erkenne(mime, inhalt())
    assert "Baumarkt" in text
    assert "23,80" in text


@ohne_tesseract
def test_upload_foto_fuellt_vor(angemeldet, session):
    angemeldet.post(
        "/belege/hochladen",
        data={"dateien": [(io.BytesIO(belegfoto()), "kassenzettel.png")]},
        content_type="multipart/form-data",
    )
    beleg = session.execute(select(Beleg)).scalar_one()
    assert beleg.vorschlag["quelle"] == "ocr"
    assert beleg.vorschlag["betrag_cent"] == 2380
    assert beleg.vorschlag["belegnummer"] == "2026-555"
    seite = angemeldet.get(f"/belege/{beleg.id}").get_data(as_text=True)
    assert "aus der Texterkennung vorausgefüllt" in seite


def test_abschaltbar(app):
    app.config["TEXTERKENNUNG"] = False
    try:
        with app.app_context():
            assert texterkennung.erkenne("image/png", belegfoto()) is None
    finally:
        app.config["TEXTERKENNUNG"] = True


def test_kaputtes_bild(app):
    with app.app_context():
        assert texterkennung.erkenne("image/png", b"\x89PNG\r\n\x1a\nkaputt") is None


def test_ohne_tesseract(app, monkeypatch):
    monkeypatch.setattr(texterkennung.shutil, "which", lambda _: None)
    with app.app_context():
        assert texterkennung.erkenne("image/png", belegfoto()) is None


# ---------- Präparierte Dateien (Speicherbomben) ----------


def test_massstab_begrenzt_die_bildgroesse():
    """Kleine Seiten bekommen 300 dpi, große höchstens MAX_KANTE Pixel an der langen Kante."""
    assert texterkennung.massstab(420, 595) == pytest.approx(300 / 72)  # A5
    assert 842 * texterkennung.massstab(595, 842) == pytest.approx(texterkennung.MAX_KANTE)  # A4
    for breite, hoehe in [(5000, 5000), (14400, 14400), (200, 1_000_000)]:
        faktor = texterkennung.massstab(breite, hoehe)
        assert max(breite, hoehe) * faktor <= texterkennung.MAX_KANTE + 1
    assert texterkennung.massstab(0, 0) == 0
    assert texterkennung.massstab(float("nan"), 10) == 0
    assert texterkennung.massstab(10, float("inf")) == 0


def riesenseite_pdf(kante: int = 14400) -> bytes:
    """Wenige hundert Bytes, aber eine Seite von 5 × 5 Metern ohne Text."""
    teile = [
        b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n",
        b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n",
        f"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 {kante} {kante}]>>endobj\n".encode(),
    ]
    daten = b"%PDF-1.4\n"
    stellen = []
    for teil in teile:
        stellen.append(len(daten))
        daten += teil
    xref = len(daten)
    daten += b"xref\n0 4\n0000000000 65535 f \n"
    daten += b"".join(f"{s:010d} 00000 n \n".encode() for s in stellen)
    daten += f"trailer<</Size 4/Root 1 0 R>>\nstartxref\n{xref}\n%%EOF\n".encode()
    return daten


@ohne_tesseract
def test_pdf_mit_riesenseite_wird_klein_gerendert(app, monkeypatch):
    gesehen = []
    echt = texterkennung._ocr
    monkeypatch.setattr(texterkennung, "_ocr", lambda bild: gesehen.append(bild.size) or echt(bild))
    with app.app_context():
        texterkennung.erkenne("application/pdf", riesenseite_pdf())
    assert gesehen, "Seite wurde nicht gerendert"
    assert max(gesehen[0]) <= texterkennung.MAX_KANTE + 1


def test_bild_mit_riesenmassen_wird_nicht_entpackt(app, monkeypatch):
    """Ein einfarbiges PNG mit 100 Megapixeln ist als Datei winzig, entpackt aber riesig."""
    monkeypatch.setattr(texterkennung, "verfuegbar", lambda: True)
    monkeypatch.setattr(texterkennung, "MAX_SPEICHER", 1_000_000)
    monkeypatch.setattr(
        texterkennung, "_ocr", lambda bild: pytest.fail("zu großes Bild wurde verarbeitet")
    )
    puffer = io.BytesIO()
    Image.new("L", (2000, 2000), "white").save(puffer, format="PNG")
    with app.app_context():
        assert texterkennung.erkenne("image/png", puffer.getvalue()) is None


@pytest.mark.parametrize("fehler", [MemoryError(), ValueError("x"), Image.DecompressionBombError()])
def test_fehler_bei_der_erkennung_brechen_nichts_ab(app, monkeypatch, fehler):
    monkeypatch.setattr(texterkennung, "verfuegbar", lambda: True)

    def kaputt(_bild):
        raise fehler

    monkeypatch.setattr(texterkennung, "_ocr", kaputt)
    with app.app_context():
        assert texterkennung.erkenne("image/png", belegfoto()) is None


def test_upload_uebersteht_fehler_beim_auslesen(angemeldet, session, monkeypatch):
    """Scheitert das Auslesen unerwartet, kommt der Beleg trotzdem an, nur ohne Vorschlag."""
    from app.services import belege

    def kaputt(_mime, _inhalt):
        raise RuntimeError("präparierte Datei")

    monkeypatch.setattr(belege, "lies_aus", kaputt)
    antwort = angemeldet.post(
        "/belege/hochladen",
        data={"dateien": (io.BytesIO(belegfoto()), "foto.png")},
        follow_redirects=True,
    )
    assert antwort.status_code == 200
    beleg = session.execute(select(Beleg)).scalar_one()
    assert beleg.text is None and beleg.vorschlag is None
