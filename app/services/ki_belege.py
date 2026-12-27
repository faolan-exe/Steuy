"""Neue Belege mit KI auslesen, im Hintergrund nach dem Hochladen.

Ablauf: Der Beleg ist sofort da (mit dem, was steuy selbst erkennt) und wartet. Ein Thread liest
ihn aus und ergänzt den Vorschlag. Die Seite des Belegs fragt nach, bis das Ergebnis da ist.
Bleibt ein Beleg liegen (Neustart mitten im Lesen), holt ihn der Zeitplan-Dienst nach.
"""

import base64
import io
import json
import threading
from datetime import UTC, datetime, timedelta

import anthropic
from flask import Flask, current_app
from PIL import Image, ImageOps
from pypdf import PdfReader
from sqlalchemy import or_, select

from app.domain.ki_beleg import Ergebnis, KategorieInfo, antwortformat, anweisung, pruefe
from app.domain.zahlung import ZAHLUNGSARTEN
from app.extensions import db
from app.models import Beleg, Buchung, Kategorie
from app.services import ablage, ki, texterkennung
from app.services.einrichtung import aktuelles_gewerbe

MIMES = ("application/pdf", "image/jpeg", "image/png", "application/xml")
MAX_SEITEN = 20
MAX_XML_ZEICHEN = 150_000
MAX_KANTE = 2400  # Pixel: reicht für kleine Schrift auf dem Bon und hält die Kosten niedrig
MAX_BILDBYTES = 4 * 1024 * 1024
HAENGT_NACH = timedelta(minutes=10)
_laeuft = threading.Lock()


def soll_lesen(mime: str) -> bool:
    return mime in MIMES and ki.belege_an()


# ---------- Beleg vorbereiten ----------


def _bild(inhalt: bytes, mime: str) -> tuple[str, bytes]:
    with texterkennung.EINZELN:  # nie zwei große Bilder zugleich im Speicher
        bild = texterkennung.oeffne_bild(inhalt)  # prüft die Maße vor dem Entpacken
        if bild is None:
            raise ki.KiFehler("Das Bild ist zu groß.")
        if max(bild.size) <= MAX_KANTE and len(inhalt) <= MAX_BILDBYTES:
            return mime, inhalt
        bild = bild.convert("RGB")
        ImageOps.exif_transpose(bild, in_place=True)
        bild.thumbnail((MAX_KANTE, MAX_KANTE), Image.Resampling.LANCZOS)
        puffer = io.BytesIO()
        bild.save(puffer, format="JPEG", quality=88)
        return "image/jpeg", puffer.getvalue()


def _inhaltsblock(beleg: Beleg) -> dict:
    inhalt = ablage.lies(beleg.sha256)
    if beleg.mime == "application/xml":
        text = inhalt.decode("utf-8", "replace")
        if len(text) > MAX_XML_ZEICHEN:
            raise ki.KiFehler("Die E-Rechnung ist zu groß für die KI.")
        return {"type": "text", "text": f"<beleg>\n{text}\n</beleg>"}
    if beleg.mime == "application/pdf":
        seiten = PdfReader(io.BytesIO(inhalt))
        if seiten.is_encrypted:
            raise ki.KiFehler("Die PDF ist mit einem Passwort geschützt.")
        if len(seiten.pages) > MAX_SEITEN:
            raise ki.KiFehler(f"Die PDF hat mehr als {MAX_SEITEN} Seiten. Bitte selbst ausfüllen.")
        art, mime = "document", beleg.mime
    else:
        art = "image"
        mime, inhalt = _bild(inhalt, beleg.mime)
    daten = base64.standard_b64encode(inhalt).decode()
    return {"type": art, "source": {"type": "base64", "media_type": mime, "data": daten}}


def _kategorien() -> list[KategorieInfo]:
    zeilen = db.session.execute(
        select(Kategorie).where(Kategorie.aktiv).order_by(Kategorie.sortierung, Kategorie.id)
    ).scalars()
    return [KategorieInfo(k.id, k.name, k.art, k.beschreibung) for k in zeilen]


# ---------- Auslesen ----------


def frage_ki(beleg: Beleg) -> Ergebnis:
    kategorien = _kategorien()
    zahlungsarten = list(ZAHLUNGSARTEN)
    modell = ki.modell()
    betrieb = aktuelles_gewerbe()
    antwort = ki.client().beta.messages.create(
        model=modell,
        max_tokens=16000,
        system=[
            {
                "type": "text",
                "text": anweisung(kategorien, f"{betrieb.name} ({betrieb.inhaber})"),
                "cache_control": {"type": "ephemeral"},
            }
        ],
        messages=[
            {
                "role": "user",
                "content": [
                    _inhaltsblock(beleg),
                    {"type": "text", "text": "Lies diesen Beleg aus."},
                ],
            }
        ],
        output_config={
            "effort": "medium",
            "format": antwortformat(kategorien, zahlungsarten),
        },
        **ki.ausweichmodell(modell),
    )
    if antwort.stop_reason != "end_turn":
        current_app.logger.warning("KI-Beleg %s: Ende mit %s", beleg.id, antwort.stop_reason)
        raise ki.KiFehler("Die KI konnte diesen Beleg nicht auslesen. Bitte selbst ausfüllen.")
    texte = [b.text for b in antwort.content if b.type == "text"]
    try:
        daten = json.loads(texte[-1])
    except (IndexError, ValueError) as fehler:
        raise ki.KiFehler("Die KI hat nicht richtig geantwortet.") from fehler
    if not isinstance(daten, dict):
        raise ki.KiFehler("Die KI hat nicht richtig geantwortet.")
    return pruefe(daten, kategorien, zahlungsarten)


def ergaenze(bisher: dict | None, e: Ergebnis) -> dict:
    """Vorschlag aus eigener Erkennung und KI. Bei E-Rechnungen gelten die Werte aus der Datei:
    Sie stehen dort eindeutig, die KI ergänzt nur Kategorie und Beschreibung."""
    bisher = bisher or {}
    hinweise = list(e.hinweise)
    aus_datei = bisher.get("quelle") in ("xrechnung", "zugferd")
    neu = {
        "lieferant": e.partner,
        "belegnummer": e.belegnummer,
        "datum": e.belegdatum.isoformat() if e.belegdatum else None,
        "betrag_cent": e.betrag_cent,
        "zahlungsart": e.zahlungsart,
    }
    ergebnis = {**bisher}
    for feld, wert in neu.items():
        if wert is not None and not (aus_datei and bisher.get(feld)):
            ergebnis[feld] = wert
    gelesen = bisher.get("betrag_cent")
    if not aus_datei and gelesen and e.betrag_cent and gelesen != e.betrag_cent:
        hinweise.append(
            f"Beim Betrag sind sich KI ({_euro(e.betrag_cent)}) und Texterkennung "
            f"({_euro(gelesen)}) nicht einig."
        )
    if aus_datei and bisher.get("hinweis"):
        hinweise.insert(0, bisher["hinweis"])
    return {
        **ergebnis,
        "quelle": bisher["quelle"] if aus_datei else "ki",
        "ki": True,
        "art": e.art,
        "kategorie_id": e.kategorie_id,
        "beschreibung": e.beschreibung,
        "bezahlt_am": e.bezahlt_am.isoformat() if e.bezahlt_am else None,
        "hinweis": " ".join(hinweise) or None,
    }


def _euro(cent: int) -> str:
    return f"{cent // 100:,}".replace(",", ".") + f",{cent % 100:02d} €"


# ---------- Warteschlange ----------


def _naechster() -> int | None:
    """Holt den nächsten wartenden Beleg und kennzeichnet ihn. Mehrere Prozesse kommen sich
    dabei nicht in die Quere (SKIP LOCKED)."""
    jetzt = datetime.now(UTC)
    beleg = db.session.execute(
        select(Beleg)
        .where(
            Beleg.verworfen.is_(False),
            ~Beleg.buchungen.any(Buchung.storno_von_id.is_(None)),  # inzwischen von Hand gebucht
            or_(
                Beleg.ki_status == "wartet",
                (Beleg.ki_status == "laeuft") & (Beleg.ki_seit < jetzt - HAENGT_NACH),
            ),
        )
        .order_by(Beleg.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).scalar_one_or_none()
    if beleg is None:
        db.session.rollback()
        return None
    beleg.ki_status, beleg.ki_seit, beleg.ki_fehler = "laeuft", jetzt, None
    db.session.commit()
    return beleg.id


def _lies(beleg_id: int) -> None:
    beleg = db.session.get(Beleg, beleg_id)
    try:
        ergebnis = frage_ki(beleg)
        beleg.vorschlag = ergaenze(beleg.vorschlag, ergebnis)
        beleg.ki_status = "fertig"
    except Exception as fehler:  # noqa: BLE001 - ein Beleg darf die anderen nicht aufhalten
        db.session.rollback()
        beleg = db.session.get(Beleg, beleg_id)
        beleg.ki_status, beleg.ki_fehler = "fehler", ki.meldung(fehler)
        if not isinstance(fehler, ki.KiFehler | anthropic.APIError):
            current_app.logger.exception("KI-Beleg %s nicht auslesbar", beleg_id)
        else:
            current_app.logger.warning("KI-Beleg %s: %s", beleg_id, type(fehler).__name__)
    db.session.commit()


def arbeite_ab(hoechstens: int = 50) -> int:
    """Liest wartende Belege nacheinander aus. Gibt zurück, wie viele es waren."""
    anzahl = 0
    while anzahl < hoechstens and ki.belege_an():
        beleg_id = _naechster()
        if beleg_id is None:
            break
        _lies(beleg_id)
        anzahl += 1
    return anzahl


def starte_im_hintergrund(app: Flask) -> bool:
    """Ein Thread je Prozess. Läuft schon einer, nimmt er die neuen Belege mit."""
    if app.testing or not _laeuft.acquire(blocking=False):
        return False

    def lauf():
        try:
            with app.app_context():
                arbeite_ab()
        except Exception:  # noqa: BLE001  Hintergrund: nie die App stören
            app.logger.exception("KI-Belege: Fehler im Hintergrund")
        finally:
            with app.app_context():
                db.session.remove()
            _laeuft.release()

    threading.Thread(target=lauf, name="ki-belege", daemon=True).start()
    return True


def stelle_an(beleg: Beleg) -> None:
    """Beleg (noch einmal) auslesen lassen."""
    if beleg.mime not in MIMES:
        raise ki.KiFehler("Diese Datei kann die KI nicht lesen.")
    if not ki.schluessel_da():
        raise ki.KiFehler("Bitte zuerst unter Einstellungen → KI einen API-Schlüssel eintragen.")
    beleg.ki_status, beleg.ki_fehler, beleg.ki_seit = "wartet", None, datetime.now(UTC)
    db.session.commit()
