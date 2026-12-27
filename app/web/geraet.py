"""Bekannte Geräte: ein Cookie, das nach einer erfolgreichen Anmeldung im Browser bleibt.

Wozu: Die Anmeldung sperrt ein Konto nach vielen Fehlversuchen, auch über viele Adressen
hinweg. Ohne Ausnahme könnte jeder, der die E-Mail-Adresse kennt, den Inhaber mit absichtlich
falschen Passwörtern dauerhaft aussperren. Ein Gerät, von dem sich das Konto schon einmal
richtig angemeldet hat, bekommt deshalb seinen eigenen Zähler (app/services/anmeldung.py).

Das Cookie ist kein Anmeldeersatz: Es enthält nur eine zufällige Gerätekennung und, für welche
Konten sie gilt (als Prüfsumme). Passwort und zweiter Faktor bleiben nötig. Ändert sich das
Passwort oder die Zwei-Faktor-Anmeldung, gilt kein Gerät mehr als bekannt, und alle bekannten
Geräte eines Kontos haben zusammen eine feste Zahl an Versuchen.
"""

import secrets

from flask import Response, current_app, request
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy import select

from app.extensions import db
from app.models import Nutzer
from app.services.anmeldung import _hash, sauber

COOKIE = "steuy_geraet"
GUELTIG = 180 * 86400  # Sekunden
MAX_KONTEN = 5


def _zeichner() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="steuy-geraet")


def _konto(nutzer: Nutzer) -> str:
    # Mit dem Stand der Zugangsdaten: Nach einem Passwortwechsel ist kein Gerät mehr bekannt
    return _hash(f"{nutzer.id}:{nutzer.geraete_version or 0}", "geraet-konto")[:32]


def _lies() -> dict:
    roh = request.cookies.get(COOKIE, "")
    if not roh or len(roh) > 1000:
        return {}
    try:
        daten = _zeichner().loads(roh, max_age=GUELTIG)
    except BadSignature:
        return {}
    if not isinstance(daten, dict) or not isinstance(daten.get("id"), str):
        return {}
    konten = daten.get("konten")
    daten["konten"] = [k for k in konten if isinstance(k, str)] if isinstance(konten, list) else []
    return daten


def kennung_fuer(email: str | None) -> str | None:
    """Die Gerätekennung, wenn sich dieses Konto von diesem Browser schon angemeldet hat."""
    daten = _lies()
    if not email or not daten:
        return None
    nutzer = db.session.execute(
        select(Nutzer).where(Nutzer.email == sauber(email))
    ).scalar_one_or_none()
    return daten["id"] if nutzer and _konto(nutzer) in daten["konten"] else None


def merke(antwort: Response, nutzer: Nutzer) -> Response:
    """Nach einer vollständigen Anmeldung: Dieses Gerät gehört jetzt zu diesem Konto."""
    daten = _lies() or {"id": secrets.token_urlsafe(16), "konten": []}
    konto = _konto(nutzer)
    daten["konten"] = ([konto] + [k for k in daten["konten"] if k != konto])[:MAX_KONTEN]
    antwort.set_cookie(
        COOKIE,
        _zeichner().dumps(daten),
        max_age=GUELTIG,
        httponly=True,
        samesite="Lax",
        secure=request.is_secure,
        path="/anmelden",
    )
    return antwort
