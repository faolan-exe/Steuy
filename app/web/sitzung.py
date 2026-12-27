"""Sitzungen: sicheres Cookie, Anmelden an einer Stelle, Höchstdauer.

- Die Kennzeichnung „Secure“ hing an einer Einstellung, die unter Docker praktisch immer aus
  war. Jetzt gilt sie für jede Anfrage, die über https ankommt. Im eigenen Netz über http
  funktioniert die Anmeldung weiter.
- Jede Anmeldung läuft über melde_an(): alte Sitzungsdaten weg (kein Unterschieben einer
  vorbereiteten Sitzung), Zeitpunkt merken. Spätestens nach SITZUNG_MAX_TAGE ist Schluss,
  auch wenn die Sitzung ständig benutzt wird (eine kopierte Sitzung lebt sonst ewig).
"""

import time
from functools import wraps

from flask import Flask, current_app, flash, redirect, request, session, url_for
from flask.sessions import SecureCookieSessionInterface
from flask_login import login_user

ANGEMELDET_AM = "angemeldet_am"
MIT_PASSKEY = "mit_passkey"  # Passkey mit Nutzerprüfung zählt als Zwei-Faktor-Anmeldung
BESTAETIGT_AM = "bestaetigt_am"  # Passwort für heikle Änderungen noch einmal eingegeben


class Sitzungen(SecureCookieSessionInterface):
    def get_cookie_secure(self, app: Flask) -> bool:
        return bool(app.config["SESSION_COOKIE_SECURE"]) or request.is_secure


def registriere(app: Flask) -> None:
    app.session_interface = Sitzungen()


def melde_an(nutzer, mit_passkey: bool = False) -> None:
    session.clear()
    login_user(nutzer)
    session[ANGEMELDET_AM] = time.time()
    if mit_passkey:
        session[MIT_PASSKEY] = True


def zu_alt() -> bool:
    """Ob die Anmeldung die Höchstdauer überschritten hat. Sitzungen von vor diesem Update
    haben noch keinen Zeitpunkt, für sie beginnt die Frist jetzt."""
    grenze = current_app.config.get("SITZUNG_MAX_TAGE", 7) * 86400
    seit = session.get(ANGEMELDET_AM)
    if not isinstance(seit, int | float):
        # Eine Stunde zurück: Die Frist läuft ab jetzt, aber als „frisch angemeldet“ (für
        # heikle Änderungen ohne Passwortabfrage) zählt eine alte Sitzung nicht.
        session[ANGEMELDET_AM] = time.time() - 3600
        return False
    return bool(grenze and time.time() - seit > grenze)


def frisch_angemeldet(minuten: int = 10) -> bool:
    seit = session.get(ANGEMELDET_AM)
    return isinstance(seit, int | float) and time.time() - seit <= minuten * 60


def bestaetigt(minuten: int = 10) -> bool:
    """Für heikle Änderungen am eigenen Konto (Passkey, Zwei-Faktor): gerade erst angemeldet
    oder das Passwort gerade noch einmal eingegeben. Eine offen gelassene oder kopierte
    Sitzung allein reicht dafür nicht."""
    wann = session.get(BESTAETIGT_AM)
    kuerzlich = isinstance(wann, int | float) and time.time() - wann <= minuten * 60
    return kuerzlich or frisch_angemeldet(minuten)


def merke_bestaetigung() -> None:
    session[BESTAETIGT_AM] = time.time()


def mit_passkey_angemeldet() -> bool:
    # Der zweite Name stammt aus Sitzungen von vor Version 0.13
    return session.get(MIT_PASSKEY) is True or session.get("passkey_anmeldung") is True


def braucht_bestaetigung(zurueck: str | None = None):
    """Für Routen, die Konten und Rechte ändern: Abgeschickte Änderungen gehen nur, wenn das
    Passwort gerade bestätigt wurde. `zurueck` ist die Seite (Endpunkt), auf die es danach
    weitergeht; ohne Angabe die aufgerufene Seite selbst."""

    def dekorator(funktion):
        @wraps(funktion)
        def pruefen(*args, **kwargs):
            if request.method == "POST" and not bestaetigt():
                flash("Bitte bestätige zuerst dein Passwort und schicke die Änderung dann erneut.")
                ziel = url_for(zurueck) if zurueck else request.path
                return redirect(url_for("profil.bestaetigen", weiter=ziel))
            return funktion(*args, **kwargs)

        return pruefen

    return dekorator
