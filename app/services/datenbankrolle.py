"""Eingeschränkte Datenbankrolle für den laufenden Betrieb.

Die Rolle, mit der die Datenbank angelegt wurde, darf alles: Tabellen ändern, Schutz-Trigger
abschalten, Programme auf dem Datenbankserver starten. Damit laufen nur noch die Migrationen
beim Start. Die App selbst meldet sich danach mit einer Rolle an, die nur Zeilen lesen und
schreiben darf. Wer in die App einbricht, kann so weder die Unveränderbarkeit der Buchungen
noch das Änderungsprotokoll aushebeln.

Das Passwort der Laufzeitrolle wird aus dem der Hauptrolle abgeleitet (nicht umkehrbar), eine
weitere Einstellung in der .env ist nicht nötig.
"""

import hashlib
import re

from flask import current_app
from sqlalchemy import text
from sqlalchemy.engine import Connection, make_url

from app.extensions import db

ROLLE = "steuy_app"
_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def laufzeit_passwort(hauptpasswort: str) -> str:
    return hashlib.sha256(f"steuy-laufzeitrolle:{hauptpasswort}".encode()).hexdigest()[:48]


def lege_rolle_an(verbindung: Connection, rolle: str, passwort: str) -> None:
    """Rolle anlegen oder auffrischen: nur Zeilen lesen und schreiben, sonst nichts."""
    if not _NAME.match(rolle) or not re.fullmatch(r"[0-9a-f]{16,64}", passwort):
        raise ValueError("Ungültiger Rollenname oder ungültiges Passwort.")
    vorhanden = verbindung.execute(
        text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": rolle}
    ).scalar()
    # Name und Passwort sind oben geprüft (nur Kleinbuchstaben, Ziffern, Unterstrich bzw. Hex).
    # Rollenbefehle nehmen keine gebundenen Parameter an.
    verbindung.execute(
        text(
            f"{'ALTER' if vorhanden else 'CREATE'} ROLE {rolle} LOGIN NOSUPERUSER NOCREATEDB "
            f"NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '{passwort}'"
        )
    )
    datenbank = verbindung.execute(text("SELECT current_database()")).scalar()
    verbindung.execute(text(f'GRANT CONNECT ON DATABASE "{datenbank}" TO {rolle}'))
    verbindung.execute(text(f"GRANT USAGE ON SCHEMA public TO {rolle}"))
    verbindung.execute(text(f"REVOKE CREATE ON SCHEMA public FROM {rolle}"))
    # Bei Datenbanken, die vor PostgreSQL 15 angelegt wurden, durfte jede Rolle im Schema
    # Tabellen anlegen. Das braucht hier niemand außer dem Eigentümer.
    verbindung.execute(text("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
    verbindung.execute(text(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {rolle}"))
    verbindung.execute(
        text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {rolle}")
    )
    verbindung.execute(text(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {rolle}"))
    # Der Stand der Migrationen ist für die App nur lesbar
    if verbindung.execute(text("SELECT to_regclass('public.alembic_version')")).scalar():
        verbindung.execute(
            text(f"REVOKE INSERT, UPDATE, DELETE ON public.alembic_version FROM {rolle}")
        )


def laufzeit_adresse() -> str:
    """Adresse der Datenbank für den Betrieb. Legt die Laufzeitrolle dabei an.

    Darf die eingestellte Rolle keine Rollen anlegen (fremd verwaltete Datenbank) oder meldet
    sie sich ohne Passwort an, bleibt es bei der eingestellten Adresse."""
    adresse = make_url(current_app.config["SQLALCHEMY_DATABASE_URI"])
    eingestellt = adresse.render_as_string(hide_password=False)
    if not adresse.password or adresse.username == ROLLE:
        return eingestellt
    passwort = laufzeit_passwort(adresse.password)
    # Andere Fehler (Datenbank gerade nicht erreichbar) gehen bewusst nach oben: Der Aufrufer
    # versucht es erneut. Stumm mit der Hauptrolle weiterzulaufen wäre der falsche Ausweg.
    with db.engine.begin() as verbindung:
        darf = verbindung.execute(
            text("SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user")
        ).scalar()
        if not darf:
            current_app.logger.warning(
                "Die Datenbankrolle darf keine Rollen anlegen (fremd verwaltete Datenbank?). "
                "steuy läuft mit der eingestellten Rolle weiter."
            )
            return eingestellt
        # Nur ein Lauf zur selben Zeit, sonst stolpern zwei gleichzeitige Starts übereinander
        verbindung.execute(text("SELECT pg_advisory_xact_lock(748212901)"))
        lege_rolle_an(verbindung, ROLLE, passwort)
    return adresse.set(username=ROLLE, password=passwort).render_as_string(hide_password=False)
