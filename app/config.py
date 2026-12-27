"""Konfiguration aus Umgebungsvariablen."""

import os


def _datenbank() -> str:
    """Adresse der Datenbank: aus DATABASE_URL oder, im Docker-Betrieb, aus der Datei, die der
    Dienst „vorbereitung“ schreibt (dort steht die eingeschränkte Rolle für den Betrieb)."""
    adresse = os.environ.get("DATABASE_URL")
    datei = os.environ.get("DATABASE_URL_DATEI")
    if not adresse and datei:
        try:
            with open(datei, encoding="utf-8") as inhalt:
                adresse = inhalt.read().strip()
        except OSError as fehler:
            raise RuntimeError(
                f"Die Datei {datei} mit der Adresse der Datenbank fehlt. Sie entsteht beim "
                "Start durch den Dienst „vorbereitung“: docker compose up -d"
            ) from fehler
    return adresse or "postgresql+psycopg://localhost/steuy"


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY")
    SQLALCHEMY_DATABASE_URI = _datenbank()
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    # Öffentliche Adresse, z. B. https://buchhaltung.example.de, für Links in E-Mails
    BASIS_URL = os.environ.get("BASIS_URL", "").rstrip("/")
    # Cookie nur über verschlüsselte Verbindungen senden. Ohne Angabe (oder leer) automatisch:
    # immer, wenn die öffentliche Adresse https:// ist, und sonst bei jeder Anfrage, die über
    # https kommt (app/web/sitzung.py). Mit 1 erzwingen, mit 0 gilt nur noch die Automatik je
    # Anfrage.
    _SICHER = os.environ.get("SESSION_COOKIE_SECURE") or (
        "1" if BASIS_URL.startswith("https://") else "0"
    )
    SESSION_COOKIE_SECURE = _SICHER == "1"
    REMEMBER_COOKIE_SECURE = SESSION_COOKIE_SECURE
    # Nach so vielen Stunden ohne Aktivität ist man abgemeldet (0 = nie)
    LEERLAUF_STUNDEN = float(os.environ.get("LEERLAUF_STUNDEN", "8"))
    # Spätestens nach so vielen Tagen ist eine neue Anmeldung nötig, auch bei täglicher Nutzung
    SITZUNG_MAX_TAGE = float(os.environ.get("SITZUNG_MAX_TAGE", "7"))
    # Nur für die Einrichtung von außerhalb des eigenen Netzes (app/web/einrichtung.py)
    EINRICHTUNGS_CODE = os.environ.get("EINRICHTUNGS_CODE", "")
    # Das Formular-Sicherheitszeichen gilt so lange wie die Anmeldung. Sonst wären nach einer
    # Stunde (Standard von Flask-WTF) alle Eingaben weg, obwohl man noch angemeldet ist.
    WTF_CSRF_TIME_LIMIT = None
    WTF_I18N_ENABLED = False  # Übersetzungen kommen direkt aus WTForms (app/extensions.py)
    # Anzahl vorgeschalteter Reverse Proxys (z. B. 1 für Caddy/nginx), sonst 0
    PROXY_ANZAHL = int(os.environ.get("PROXY_ANZAHL", "0"))
    # Aus dem Internet nur über HTTPS, im eigenen Netz auch ohne (app/web/nur_https.py)
    NUR_HTTPS_VON_AUSSEN = os.environ.get("NUR_HTTPS_VON_AUSSEN", "1") != "0"
    # Weitere Netze, die als eigenes Netz gelten, z. B. "203.0.113.0/24, 2001:db8::/48"
    INTERNE_NETZE = os.environ.get("INTERNE_NETZE", "")
    # Unveränderliche Dateien (Rechnungs-PDFs, später Belege). Gehört ins Backup.
    ABLAGE_VERZEICHNIS = os.environ.get("ABLAGE_VERZEICHNIS", "instance/ablage")
    # Update-Prüfung: GitHub-Repository, optional ein Token (nur nötig bei privatem Repository)
    UPDATE_REPO = os.environ.get("UPDATE_REPO", "faolan-exe/Steuy")
    UPDATE_TOKEN = os.environ.get("UPDATE_TOKEN", "")
    # Gemeinsamer Ordner mit dem Update-Dienst des Servers (im LXC-Setup eingebunden)
    UPDATE_VERZEICHNIS = os.environ.get("UPDATE_VERZEICHNIS", "")
    # Wie groß eine Anfrage sein darf, regelt app/web/anfrage.py je Seite (1 MB, Uploads mehr)
    # Shop-Abruf auch zu Adressen im eigenen Netz erlauben (Standard: nur ins Internet)
    SHOP_INTERN = os.environ.get("SHOP_INTERN") == "1"
    # Nur zum Entwickeln: Kundenportal auf demselben Rechner ohne https zulassen
    PORTAL_HTTP_LOKAL = os.environ.get("PORTAL_HTTP_LOKAL") == "1"
    # Texterkennung für Fotos und Scans (braucht Tesseract), mit TEXTERKENNUNG=0 abschalten
    TEXTERKENNUNG = os.environ.get("TEXTERKENNUNG", "1") != "0"
    # Ordner, in den der Scanner speichert (Scan-Eingang). Im Docker-Betrieb /daten/scan-eingang.
    SCAN_VERZEICHNIS = os.environ.get("SCAN_VERZEICHNIS", "instance/scan-eingang")
    # Steuerdatei für die Samba-Freigabe und deren Adresse im Docker-Netz (Anzeige "läuft")
    FREIGABE_VERZEICHNIS = os.environ.get("FREIGABE_VERZEICHNIS", "instance/freigabe")
    SCAN_FREIGABE_HOST = os.environ.get("SCAN_FREIGABE_HOST", "scanfreigabe")


class TestConfig(Config):
    TESTING = True
    SECRET_KEY = "nur-fuer-tests"
    WTF_CSRF_ENABLED = False
    MAIL_TESTBETRIEB = True
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        "TEST_DATABASE_URL", "postgresql+psycopg://localhost/steuy_test"
    )
