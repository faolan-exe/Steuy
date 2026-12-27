"""Verbindung zum getrennten Kundenportal: Adresse prüfen, signieren, aufrufen.

steuy ist der Client. Was das Portal antwortet, ist eine Eingabe von außen: Das Portal steht im
Internet und kann übernommen sein. Deshalb hat jeder Aufruf eine harte Gesamtfrist, folgt keiner
Weiterleitung, liest nur begrenzt viel und zeigt nie Text an, den das Portal geliefert hat.
"""

import contextlib
import contextvars
import hashlib
import hmac
import http.client
import json
import re
import secrets
import socket
import threading
import time
import urllib.parse

from flask import current_app

from app.extensions import db
from app.models import Gewerbe
from app.services.einrichtung import aktuelles_gewerbe
from app.services.geheimnis import entschluessele

ZEITLIMIT = 30
MAX_ANTWORT = 5 * 1024 * 1024
# Kleiner Zuschlag, damit ein Aufruf, der genau an der Frist endet, noch als fertig gilt
NACHLAUF = 0.3
HOSTNAME = re.compile(r"(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?")


class PortalFehler(RuntimeError):
    """Fehler mit einer Meldung, die man der Person zeigen darf."""


class PortalAblehnung(PortalFehler):
    """Das Portal ist erreichbar, nimmt aber genau diesen Eintrag nicht an (z. B. zu groß).
    Andere Einträge sind davon nicht betroffen."""

    def __init__(self, text: str, status: int = 400) -> None:
        super().__init__(text)
        self.status = status


# ---------- Adresse ----------


def pruefe_adresse(adresse: str) -> str:
    """Nur https, ohne Pfad, Zugangsdaten oder Abfrage. Über http gingen Belege und der
    Nachweis des Kopplungsschlüssels unverschlüsselt durchs Netz. Die Adresse wird aus den
    geprüften Teilen neu zusammengesetzt: Was dabei nicht vorkommt, kommt nie in einen Aufruf."""
    adresse = (adresse or "").strip()
    try:
        teile = urllib.parse.urlsplit(adresse)
        host, port = teile.hostname or "", teile.port
    except ValueError as fehler:
        raise PortalFehler(
            "Das ist keine gültige Adresse. Beispiel: https://portal.meinefirma.de"
        ) from fehler
    lokal = host in {"localhost", "127.0.0.1"} and bool(current_app.config.get("PORTAL_HTTP_LOKAL"))
    if teile.scheme != "https" and not (teile.scheme == "http" and lokal):
        raise PortalFehler("Die Adresse des Kundenportals muss mit https:// beginnen.")
    eckig = ":" in host  # IPv6-Adresse
    if not host or (not eckig and not HOSTNAME.fullmatch(host)) or "@" in teile.netloc:
        raise PortalFehler("Bitte nur die Adresse eintragen, z. B. https://portal.meinefirma.de")
    if teile.path not in ("", "/") or "?" in adresse or "#" in adresse:
        raise PortalFehler("Bitte die Adresse ohne Pfad eintragen (nichts hinter dem Namen).")
    name = f"[{host}]" if eckig else host.lower()
    return f"{teile.scheme}://{name}" + (f":{port}" if port else "")


def ursprung(adresse: str | None) -> str:
    """Schema, Name und Port: Ändert sich davon etwas, ist es ein anderer Server."""
    try:
        return pruefe_adresse(adresse or "")
    except PortalFehler:
        return ""


def eingerichtet(gewerbe: Gewerbe | None = None) -> bool:
    gewerbe = gewerbe or aktuelles_gewerbe()
    return bool(gewerbe and gewerbe.portal_adresse and gewerbe.portal_schluessel)


def verbunden(gewerbe: Gewerbe | None = None) -> bool:
    """Das getrennte Portal ist eingerichtet und eingeschaltet: Links zeigen dorthin."""
    gewerbe = gewerbe or aktuelles_gewerbe()
    return bool(gewerbe and gewerbe.portal_aktiv and eingerichtet(gewerbe))


# ---------- Signatur ----------


def signatur(
    schluessel: str,
    methode: str,
    pfad: str,
    abfrage: str,
    zeit: str,
    einmal: str,
    inhalt_sha256: str,
    typ: str = "",
    name: str = "",
) -> str:
    """Wie im Portal (portal/krypto.py): acht Zeilen aus Methode, Pfad, Abfrage, Zeit,
    Einmalwert, Prüfsumme des Inhalts, Inhaltstyp und Dateiname."""
    felder = [methode.upper(), pfad, abfrage, zeit, einmal, inhalt_sha256, typ, name]
    if any("\n" in f or "\r" in f for f in felder):
        raise ValueError("Zeilenumbruch in einem signierten Feld")
    return hmac.new(schluessel.encode(), "\n".join(felder).encode(), hashlib.sha256).hexdigest()


# ---------- Fristen ----------

_FRIST: contextvars.ContextVar[float | None] = contextvars.ContextVar("portal_frist", default=None)


@contextlib.contextmanager
def frist(sekunden: float):
    """Alle Aufrufe in diesem Block teilen sich ein Zeitbudget. Ist es verbraucht, bricht der
    nächste Aufruf sofort ab, ein laufender wird gekappt. So hält ein langsames oder
    böswilliges Portal nie eine Seite von steuy auf."""
    ende = time.monotonic() + sekunden
    bisher = _FRIST.get()
    marke = _FRIST.set(ende if bisher is None else min(bisher, ende))
    try:
        yield
    finally:
        _FRIST.reset(marke)


def _rest(zeitlimit: float) -> float:
    ende = _FRIST.get()
    if ende is None:
        return zeitlimit
    rest = ende - time.monotonic()
    if rest <= 0.2:
        raise PortalFehler(
            "Das Kundenportal antwortet zu langsam. Der Abgleich läuft später weiter."
        )
    return min(zeitlimit, rest)


def _hole(
    methode: str,
    adresse: str,
    pfad: str,
    inhalt: bytes,
    kopf: dict[str, str],
    ende: float,
    sockel: list,
    abbruch: threading.Event,
) -> tuple[int, bytes]:
    """Der eigentliche Aufruf über http.client: keine Weiterleitungen, keine Anmeldeverfahren,
    kein Proxy aus der Umgebung, Zertifikat wird geprüft. Gelesen wird in Stücken bis zur
    Obergrenze, egal was der Server über die Länge behauptet. `ende` ist die feste Endzeit:
    Vor jedem Schritt gilt nur noch die Zeit, die bis dahin bleibt."""

    def rest() -> float:
        bleibt = ende - time.monotonic()
        if bleibt <= 0 or abbruch.is_set():
            raise TimeoutError("Gesamtfrist für den Aufruf des Kundenportals abgelaufen")
        return bleibt

    teile = urllib.parse.urlsplit(adresse)
    klasse = http.client.HTTPSConnection if teile.scheme == "https" else http.client.HTTPConnection
    verbindung = klasse(teile.hostname, teile.port, timeout=rest())
    antwort = None
    try:
        verbindung.connect()
        # Den Socket selbst festhalten: http.client gibt ihn bei „Connection: close“ aus der
        # Hand, die Antwort liest aber weiter daraus
        sock = verbindung.sock
        sockel.append(sock)
        sock.settimeout(rest())  # auch: Hat der Aufrufer schon aufgegeben, hier aufhören
        verbindung.request(methode, pfad, body=inhalt or None, headers=kopf)
        sock.settimeout(rest())
        antwort = verbindung.getresponse()
        # Ein Puffer, keine Liste von Stücken: Ein Server, der die Antwort in Millionen
        # Ein-Byte-Stücken schickt, kostet sonst das Hundertfache an Speicher
        puffer = bytearray()
        # isclosed: Kündigt der Server „Connection: close“ an, gibt http.client den Socket frei,
        # sobald die angekündigte Länge gelesen ist. Danach ließe sich keine Frist mehr setzen.
        while len(puffer) <= MAX_ANTWORT and not antwort.isclosed():
            sock.settimeout(rest())
            stueck = antwort.read1(65536)
            if not stueck:
                break
            puffer += stueck
        return antwort.status, bytes(puffer)
    finally:
        if antwort is not None:
            with contextlib.suppress(Exception):
                antwort.close()
        verbindung.close()
        for sock in sockel:
            with contextlib.suppress(OSError):
                sock.close()


def _sende(
    methode: str, adresse: str, pfad: str, inhalt: bytes, kopf: dict[str, str], zeitlimit: float
) -> tuple[int, bytes]:
    """Ein Aufruf mit harter Gesamtfrist. Die Zeitgrenze des Sockets gilt nur je Lesevorgang:
    Ein Server, der alle paar Sekunden ein Byte schickt, hielte den Aufruf sonst beliebig lange
    offen. Deshalb läuft der Aufruf in einem eigenen Faden, und gewartet wird höchstens bis zur
    Frist. Danach wird die Verbindung gekappt, der Faden hört beim nächsten Schritt auf, und
    der Aufrufer macht weiter.
    Eigene Funktion, damit Tests hier ein nachgebautes Portal einhängen."""
    sockel: list = []
    ausgang: list = []
    abbruch = threading.Event()
    ende = time.monotonic() + zeitlimit

    def lauf() -> None:
        try:
            wert = _hole(methode, adresse, pfad, inhalt, kopf, ende, sockel, abbruch)
            ausgang.append((True, wert))
        except BaseException as fehler:  # noqa: BLE001 - wird im Aufrufer neu geworfen
            ausgang.append((False, fehler))

    faden = threading.Thread(target=lauf, daemon=True, name="kundenportal-aufruf")
    faden.start()
    faden.join(zeitlimit + NACHLAUF)
    if faden.is_alive() or not ausgang:
        # Erst das Zeichen, dann die Sockets: Verbindet der Faden gerade noch, sieht er das
        # Zeichen, sobald er den Socket hat, und hört auf
        abbruch.set()
        for sock in list(sockel):
            # Über die Grundklasse: Bei einer verschlüsselten Verbindung bleibt deren eigener
            # Zustand unberührt, der wartende Lesevorgang im anderen Faden endet trotzdem
            with contextlib.suppress(OSError):
                socket.socket.shutdown(sock, socket.SHUT_RDWR)
        raise TimeoutError("Gesamtfrist für den Aufruf des Kundenportals abgelaufen")
    gut, wert = ausgang.pop()
    if not gut:
        raise wert
    return wert


# Antworten des Portals, bei denen nur dieser eine Eintrag nicht geht
ABLEHNUNGEN = {
    400: "Das Kundenportal nimmt diesen Eintrag nicht an",
    404: "Im Kundenportal fehlt, worauf sich dieser Eintrag bezieht",
    409: "Das Kundenportal meldet einen Widerspruch zu diesem Eintrag",
    413: "Dieser Eintrag ist für das Kundenportal zu groß",
    422: "Das Kundenportal nimmt diesen Eintrag nicht an",
}


def ruf(
    methode: str,
    pfad: str,
    daten: dict | None = None,
    roh: bytes | None = None,
    typ: str | None = None,
    kopf: dict | None = None,
    zeitlimit: float = ZEITLIMIT,
    ohne_transaktion: bool = False,
) -> dict:
    """Ein signierter Aufruf des Portals. Fehler kommen als PortalFehler mit festem Text: Was
    das Portal als Fehlertext schickt, wird nie angezeigt oder protokolliert. Nichts anderes
    als ein PortalFehler verlässt diese Funktion."""
    try:
        return _ruf(methode, pfad, daten, roh, typ, kopf, zeitlimit, ohne_transaktion)
    except PortalFehler:
        raise
    except Exception as fehler:  # noqa: BLE001
        # Nicht erreichbar, Zertifikat ungültig, Frist abgelaufen, eine Antwort, die kein HTTP
        # ist, oder sonst etwas Unerwartetes: für steuy alles dasselbe. Nichts davon darf als
        # anderer Fehler beim Aufrufer ankommen (Mailversand, Seiten, Dauerlauf).
        raise PortalFehler(
            "Das Kundenportal ist nicht erreichbar oder antwortet nicht richtig. Adresse und "
            "Verbindung prüfen."
        ) from fehler


KEIN_PORTAL = "Unter dieser Adresse antwortet kein steuy-Kundenportal."


def _ruf(methode, pfad, daten, roh, typ, kopf, zeitlimit, ohne_transaktion) -> dict:
    gewerbe = aktuelles_gewerbe()
    if not eingerichtet(gewerbe):
        raise PortalFehler("Das Kundenportal ist noch nicht verbunden.")
    schluessel = entschluessele(gewerbe.portal_schluessel) or ""
    adresse = pruefe_adresse(gewerbe.portal_adresse)
    if roh is not None:
        inhalt = roh
    elif daten is not None:
        inhalt, typ = json.dumps(daten, ensure_ascii=False).encode(), "application/json"
    else:
        inhalt = b""
    zeit, einmal = str(int(time.time())), secrets.token_urlsafe(18)
    weg, _, abfrage = pfad.partition("?")
    pruefsumme = hashlib.sha256(inhalt).hexdigest()
    kopfzeilen = {
        "User-Agent": "steuy",
        "X-Steuy-Zeit": zeit,
        "X-Steuy-Einmal": einmal,
        "X-Steuy-Inhalt": pruefsumme,
        **(kopf or {}),
    }
    if typ:
        kopfzeilen["Content-Type"] = typ
    kopfzeilen["X-Steuy-Signatur"] = signatur(
        schluessel,
        methode,
        weg,
        abfrage,
        zeit,
        einmal,
        pruefsumme,
        typ or "",
        kopfzeilen.get("X-Steuy-Name", ""),
    )
    if ohne_transaktion:
        # Langes Warten auf Ereignisse: so lange keine offene Transaktion in der Datenbank
        db.session.rollback()
    status, antwort = _sende(methode, adresse, pfad, inhalt, kopfzeilen, _rest(zeitlimit))
    if 300 <= status < 400:
        raise PortalFehler(
            "Das Kundenportal leitet auf eine andere Adresse weiter. Bitte die endgültige "
            "Adresse eintragen."
        )
    if status == 401:
        raise PortalFehler(
            "Das Kundenportal lehnt die Signatur ab. Kopplungsschlüssel prüfen, und ob die "
            "Uhren beider Rechner stimmen."
        )
    if status == 403:
        raise PortalFehler(
            "Das Kundenportal lässt diese Adresse nicht zu (Einstellung PORTAL_STEUY_ADRESSE "
            "dort) oder ist nur über https erreichbar."
        )
    if status == 429:
        raise PortalFehler("Das Kundenportal bremst gerade. In einigen Minuten erneut versuchen.")
    if status == 413:
        # Kann auch der Webserver vor dem Portal sagen, ohne dass das Portal selbst antwortet
        raise PortalAblehnung(f"{ABLEHNUNGEN[413]} (Antwort 413).", 413)
    if len(antwort) > MAX_ANTWORT:
        raise PortalFehler("Die Antwort des Kundenportals ist zu groß.")
    try:
        ergebnis = json.loads(antwort.decode()) if antwort else None
    except (ValueError, RecursionError):
        ergebnis = None
    # Das Portal antwortet immer mit einem JSON-Objekt, auch im Fehlerfall. Alles andere kommt
    # von etwas anderem unter dieser Adresse (Wartungsseite, falscher Server): Das ist kein
    # Urteil über einen einzelnen Eintrag, sondern ein Grund, den ganzen Lauf abzubrechen.
    if not isinstance(ergebnis, dict):
        raise PortalFehler(KEIN_PORTAL)
    if status in ABLEHNUNGEN:
        if "fehler" not in ergebnis:
            raise PortalFehler(KEIN_PORTAL)
        raise PortalAblehnung(f"{ABLEHNUNGEN[status]} (Antwort {status}).", status)
    if status >= 400:
        raise PortalFehler(f"Das Kundenportal meldet einen Fehler (Antwort {status}).")
    # Schreibende Aufrufe bestätigt das Portal ausdrücklich. Ein bloßes „200“ reicht nicht.
    if methode != "GET" and type(ergebnis.get("ok")) is not bool:
        raise PortalFehler(KEIN_PORTAL)
    return ergebnis


def zustand() -> dict:
    return ruf("GET", "/sync/v1/zustand")
