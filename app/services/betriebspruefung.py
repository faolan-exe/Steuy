"""Prüft, ob steuy so betrieben wird, dass es im offenen Internet stehen kann.

Die Hinweise sehen nur Admins (Einstellungen → Update). Sie nennen, was nicht stimmt und was
zu tun ist. Geprüft wird nur, was steuy selbst sehen kann.
"""

import os
from dataclasses import dataclass
from pathlib import Path

from flask import current_app, request
from sqlalchemy import text

from app.extensions import db
from app.web.nur_https import ist_intern

# Stand der Webserver-Einrichtung, den diese Version erwartet (scripts/webserver-einrichten.sh)
WEBSERVER_STAND = 1
WEITERGEREICHT = ("X-Forwarded-For", "X-Real-IP", "Forwarded")


@dataclass(frozen=True)
class Hinweis:
    titel: str
    text: str
    befehl: str | None = None


def _webserver_stand() -> int | None:
    """Stand, den das Einrichtungsskript hinterlegt hat. None heißt: kein Hinweis.

    - Zahl: nginx ist von steuy eingerichtet, mit diesem Stand.
    - „kein“ oder „eigen“: kein nginx von steuy bzw. eine eigene Einrichtung, die das Skript
      nicht anfasst.
    - Datei fehlt: Hinweis nur, wenn das Update per Knopfdruck eingerichtet ist (der Ordner
      ist dann für die App beschreibbar). Bei einer reinen Docker-Installation gibt es den
      Ordner zwar auch, aber keinen nginx von steuy.
    """
    ordner = current_app.config.get("UPDATE_VERZEICHNIS")
    if not ordner or not Path(ordner).is_dir():
        return None
    try:
        inhalt = (Path(ordner) / "webserver-stand").read_text(encoding="ascii").strip()[:10]
    except FileNotFoundError:
        return 0 if os.access(ordner, os.W_OK) else None
    except OSError:
        return None
    return int(inhalt) if inhalt.isdigit() else None


def hinweise() -> list[Hinweis]:
    konfig = current_app.config
    gefunden: list[Hinweis] = []

    stand = _webserver_stand()
    if stand is not None and stand < WEBSERVER_STAND:
        gefunden.append(
            Hinweis(
                "Der Webserver vor steuy ist nicht auf dem aktuellen Stand",
                "Gilt, wenn steuy mit dem Skript für LXC oder Proxmox installiert wurde (nginx "
                "im selben Container): Dieser Version liegt eine neue Einrichtung für nginx "
                "bei, mit der echten Adresse der Besucher hinter einem Reverse Proxy, einer "
                "Bremse für Anmeldeversuche und kleinen Anfragen als Standard. Einmalig als "
                "root auf dem Server ausführen (im Ordner von steuy), künftige Updates "
                "erledigen das selbst. Vorher prüfen: Steht noch ein Proxy davor, muss er "
                "X-Forwarded-For und X-Forwarded-Proto weitergeben, sonst kommt von außen "
                "niemand mehr durch. Läuft steuy ohne diesen nginx, gilt der Hinweis nicht.",
                "sh scripts/webserver-einrichten.sh",
            )
        )

    hat_proxy = any(request.headers.get(k) for k in WEITERGEREICHT)
    proxys = konfig.get("PROXY_ANZAHL") or 0
    gemeldet = len(
        [a for a in (request.headers.get("X-Forwarded-For") or "").split(",") if a.strip()]
    )
    if proxys > 1 and 0 < gemeldet < proxys:
        gefunden.append(
            Hinweis(
                "PROXY_ANZAHL ist höher als die Zahl der Proxys, die sich melden",
                f"In der .env steht PROXY_ANZAHL={proxys}, in der Anfrage steht aber nur "
                f"{gemeldet} Adresse. steuy hält dann alle Besucher für einen Rechner im "
                "eigenen Netz. Mit dem nginx aus der steuy-Installation ist PROXY_ANZAHL=1 "
                "richtig, auch wenn noch ein Proxy davor steht.",
            )
        )
    if hat_proxy and not proxys:
        gefunden.append(
            Hinweis(
                "steuy weiß nichts vom Reverse Proxy",
                "Anfragen kommen über einen Proxy, in der .env steht aber PROXY_ANZAHL=0. "
                "steuy hält dann alle Besucher für denselben Rechner: Eine Anmeldesperre "
                "träfe alle zugleich, und der Schutz „von außen nur über https“ greift "
                "nicht. In der .env PROXY_ANZAHL=1 setzen und steuy neu starten.",
            )
        )
    basis = konfig.get("BASIS_URL", "")
    if basis.startswith("https://") and not request.is_secure:
        intern = ist_intern(request.remote_addr, konfig.get("INTERNE_NETZE", ""))
        if not intern or hat_proxy:
            gefunden.append(
                Hinweis(
                    "steuy erkennt die verschlüsselte Verbindung nicht",
                    "Die öffentliche Adresse ist https://, diese Anfrage kommt bei steuy aber "
                    "als http an. Der Reverse Proxy muss X-Forwarded-Proto weitergeben, und "
                    "PROXY_ANZAHL muss stimmen. Sonst gehen Passkeys nicht.",
                )
            )

    if len(konfig.get("SECRET_KEY") or "") < 32:
        gefunden.append(
            Hinweis(
                "Der SECRET_KEY ist kurz",
                "Mit diesem Schlüssel sichert steuy Anmeldungen und gespeicherte Zugangsdaten. "
                "Er sollte mindestens 32 zufällige Zeichen haben. Achtung: Nach einem Wechsel "
                "müssen sich alle neu anmelden, und gespeicherte Passwörter (Mail, Shop, "
                "Zwei-Faktor) sind neu einzutragen.",
            )
        )

    try:
        darf_alles = db.session.execute(
            text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        ).scalar()
    except Exception:  # noqa: BLE001 - nur ein Hinweis, nie ein Fehler
        db.session.rollback()
        darf_alles = False
    if darf_alles and not konfig.get("TESTING"):
        gefunden.append(
            Hinweis(
                "steuy läuft mit der Hauptrolle der Datenbank",
                "Diese Rolle darf alles, auch den Schutz der festgeschriebenen Buchungen "
                "abschalten. Im Docker-Betrieb meldet sich steuy sonst mit einer "
                "eingeschränkten Rolle an. Bitte die Meldungen beim Start ansehen: "
                "docker compose logs app",
            )
        )
    return gefunden


def lage() -> dict:
    """Was steuy über die aktuelle Anfrage sieht, zur Kontrolle des Proxy-Aufbaus."""
    konfig = current_app.config
    return {
        "adresse": request.remote_addr or "unbekannt",
        "intern": ist_intern(request.remote_addr, konfig.get("INTERNE_NETZE", "")),
        "https": request.is_secure,
        "proxys": konfig.get("PROXY_ANZAHL", 0),
    }
