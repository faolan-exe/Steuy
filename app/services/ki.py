"""Verbindung zu Claude (Anthropic) mit dem eigenen API-Schlüssel des Betriebs.

Ohne Schlüssel geht nie etwas hinaus. Mit Schlüssel schickt steuy Belege zum Auslesen und Fragen
aus der Chat-Hilfe, beides getrennt abschaltbar (Einstellungen → KI). Der Schlüssel liegt
verschlüsselt in der Datenbank und taucht weder in Protokollen noch auf Seiten auf.
"""

from dataclasses import dataclass

import anthropic
from flask import current_app

from app.extensions import db
from app.services.einrichtung import aktuelles_gewerbe
from app.services.geheimnis import entschluessele, verschluessele
from app.services.protokoll import protokolliere


@dataclass(frozen=True)
class Modell:
    name: str
    text: str
    preis: str  # US-Dollar je Million Tokens, Eingabe und Ausgabe


# Reihenfolge wie im Auswahlfeld. Preise laut Anthropic, Stand Dezember 2026.
MODELLE = {
    "claude-opus-5-6": Modell("Claude Opus 5.6", "am genauesten, empfohlen", "4 $ / 20 $"),
    "claude-sonnet-5-6": Modell("Claude Sonnet 5.6", "schnell und günstiger", "2 $ / 10 $"),
    "claude-haiku-5-5": Modell("Claude Haiku 5.5", "am günstigsten", "0,10 $ / 0,50 $"),
}
STANDARD = "claude-opus-5-6"
ZEITLIMIT = 90.0


class KiFehler(RuntimeError):
    """Fehler mit einer Meldung, die man der Person zeigen darf."""


def schluessel_da() -> bool:
    gewerbe = aktuelles_gewerbe()
    return bool(gewerbe and gewerbe.ki_schluessel)


def belege_an() -> bool:
    gewerbe = aktuelles_gewerbe()
    return bool(gewerbe and gewerbe.ki_schluessel and gewerbe.ki_belege)


def chat_an() -> bool:
    gewerbe = aktuelles_gewerbe()
    return bool(gewerbe and gewerbe.ki_schluessel and gewerbe.ki_chat)


def modell() -> str:
    gewerbe = aktuelles_gewerbe()
    return gewerbe.ki_modell if gewerbe and gewerbe.ki_modell in MODELLE else STANDARD


def client() -> anthropic.Anthropic:
    gewerbe = aktuelles_gewerbe()
    schluessel = entschluessele(gewerbe.ki_schluessel) if gewerbe and gewerbe.ki_schluessel else ""
    if not schluessel:
        raise KiFehler(
            "Der API-Schlüssel fehlt oder ist nicht mehr lesbar. Bitte unter Einstellungen → KI "
            "neu eintragen."
        )
    return anthropic.Anthropic(api_key=schluessel, timeout=ZEITLIMIT, max_retries=2)


def ausweichmodell(name: str) -> dict:
    """Lehnt eine Schutzprüfung eine harmlose Anfrage ab, beantwortet sie Anthropic mit einem
    anderen Modell. Haiku kennt das nicht."""
    if name.startswith("claude-haiku"):
        return {}
    return {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}


def meldung(fehler: Exception) -> str:
    """Verständlicher Text zu einem Fehler der Schnittstelle. Details stehen im Serverprotokoll."""
    if isinstance(fehler, KiFehler):
        return str(fehler)
    if isinstance(fehler, anthropic.AuthenticationError):
        return "Anthropic lehnt den API-Schlüssel ab. Bitte unter Einstellungen → KI prüfen."
    if isinstance(fehler, anthropic.PermissionDeniedError | anthropic.NotFoundError):
        return (
            "Dein Anthropic-Konto darf dieses Modell nicht benutzen. Bitte unter Einstellungen → "
            "KI ein anderes wählen."
        )
    if isinstance(fehler, anthropic.RateLimitError):
        return "Zu viele Anfragen oder das Ausgabenlimit ist erreicht. Bitte später noch einmal."
    if isinstance(fehler, anthropic.APIStatusError):
        if fehler.status_code == 402:
            return "Das Guthaben im Anthropic-Konto reicht nicht. Bitte dort aufladen."
        if fehler.status_code == 413:
            return "Der Beleg ist zu groß für die KI."
        if fehler.status_code >= 500:
            return "Claude ist gerade überlastet. Bitte in ein paar Minuten noch einmal."
        return "Claude konnte die Anfrage nicht verarbeiten."
    if isinstance(fehler, anthropic.APIConnectionError):
        return "Claude ist nicht erreichbar. Hat der Server Zugang zum Internet?"
    return "Die KI hat nicht richtig geantwortet. Bitte noch einmal versuchen."


def teste() -> str:
    """Fragt nur das gewählte Modell ab. Kostet nichts und zeigt, ob Schlüssel und Modell gehen."""
    try:
        return client().models.retrieve(modell()).display_name
    except anthropic.APIError as fehler:
        current_app.logger.warning("KI-Test fehlgeschlagen: %s", type(fehler).__name__)
        raise KiFehler(meldung(fehler)) from fehler


def speichere(daten: dict, nutzer_id: int) -> list[str]:
    """Leeres Schlüsselfeld heißt: bisherigen behalten. Ins Protokoll kommen nur Feldnamen."""
    gewerbe = aktuelles_gewerbe()
    geaendert = []
    name = daten.get("modell")
    if name not in MODELLE:
        raise KiFehler("Bitte ein Modell aus der Liste wählen.")
    schluessel = "".join((daten.get("schluessel") or "").split())
    if schluessel and not (schluessel.startswith("sk-ant-") and 20 <= len(schluessel) <= 300):
        raise KiFehler("Das ist kein API-Schlüssel von Anthropic. Er beginnt mit „sk-ant-“.")
    if schluessel.startswith("sk-ant-admin"):
        raise KiFehler(
            "Das ist ein Admin-Schlüssel. Bitte einen normalen API-Schlüssel erzeugen und "
            "eintragen."
        )
    if daten.get("loeschen") and gewerbe.ki_schluessel:
        gewerbe.ki_schluessel = None
        geaendert.append("schluessel_geloescht")
    elif schluessel:
        gewerbe.ki_schluessel = verschluessele(schluessel)
        geaendert.append("schluessel")
    for feld, wert in (
        ("ki_modell", name),
        ("ki_belege", bool(daten.get("belege"))),
        ("ki_chat", bool(daten.get("chat"))),
    ):
        if getattr(gewerbe, feld) != wert:
            setattr(gewerbe, feld, wert)
            geaendert.append(feld)
    if geaendert:
        protokolliere("ki_einstellungen", nutzer_id=nutzer_id, details={"felder": geaendert})
        db.session.commit()
    return geaendert
