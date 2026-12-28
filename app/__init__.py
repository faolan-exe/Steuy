import click
from flask import Flask

from app.config import Config
from app.extensions import csrf, db, login_manager, migrate
from app.web.anfrage import Anfrage


def create_app(config: type[Config] = Config) -> Flask:
    app = Flask(__name__, template_folder="web/templates", static_folder="web/static")
    app.request_class = Anfrage
    app.config.from_object(config)
    if not app.config.get("SECRET_KEY"):
        raise RuntimeError("SECRET_KEY fehlt. Bitte in der .env setzen (Vorlage: .env.example).")
    # Mit dem Schlüssel lassen sich Anmeldungen fälschen und gespeicherte Zugangsdaten lesen.
    # Ein kurzer ließe sich erraten. Sehr kurze lehnt steuy ab, alles unter 32 Zeichen meldet
    # die Seite Einstellungen → Update (app/services/betriebspruefung.py).
    if len(app.config["SECRET_KEY"]) < 16 and not app.config.get("TESTING"):
        raise RuntimeError(
            "SECRET_KEY ist zu kurz (unter 16 Zeichen). Bitte einen langen Zufallswert setzen, "
            'z. B. mit: python3 -c "import secrets; print(secrets.token_hex(32))"'
        )

    # Hinter einem Reverse Proxy die echte Client-Adresse übernehmen (für die Anmeldesperre)
    if app.config.get("PROXY_ANZAHL"):
        from werkzeug.middleware.proxy_fix import ProxyFix

        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=app.config["PROXY_ANZAHL"], x_proto=1)

    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)
    csrf.init_app(app)

    from app import models  # noqa: F401  Modelle für Alembic registrieren
    from app.web import (
        allgemein,
        anlagen,
        artikel,
        auswertung,
        auth,
        belege,
        benachrichtigungen,
        einrichtung,
        einstellungen,
        gruppen,
        importieren,
        ki,
        kontakte,
        kundenportal,
        portal,
        profil,
        protokoll,
        rechnungen,
        rundgang,
        shop,
        wiederkehrend,
    )
    from app.web.filter import registriere_filter
    from app.web.zugang import registriere_zugang

    app.register_blueprint(allgemein.bp)
    app.register_blueprint(benachrichtigungen.bp)
    app.register_blueprint(gruppen.bp)
    app.register_blueprint(auth.bp)
    app.register_blueprint(einrichtung.bp)
    app.register_blueprint(einstellungen.bp)
    app.register_blueprint(kontakte.bp)
    app.register_blueprint(artikel.bp)
    app.register_blueprint(rechnungen.bp)
    app.register_blueprint(rechnungen.angebote_bp)
    app.register_blueprint(belege.bp)
    app.register_blueprint(auswertung.bp)
    app.register_blueprint(profil.bp)
    app.register_blueprint(shop.bp)
    app.register_blueprint(importieren.bp)
    app.register_blueprint(ki.bp)
    ki.registriere(app)
    app.register_blueprint(anlagen.bp)
    app.register_blueprint(rundgang.bp)
    app.register_blueprint(wiederkehrend.bp)
    app.register_blueprint(kundenportal.bp)
    app.register_blueprint(portal.bp)
    app.register_blueprint(protokoll.bp)
    registriere_filter(app)

    from app.web.hilfe import registriere as registriere_hilfe

    registriere_hilfe(app)

    from app.web.nur_https import registriere as registriere_nur_https
    from app.web.sicherheit import registriere as registriere_sicherheit
    from app.web.sitzung import registriere as registriere_sitzung

    registriere_sicherheit(app)
    registriere_sitzung(app)
    registriere_nur_https(app)  # als erste Prüfung jeder Anfrage, siehe app/web/nur_https.py
    registriere_zugang(app)

    from app.web.fehler import registriere as registriere_fehlerseiten

    registriere_fehlerseiten(app)

    @app.cli.command("wiederkehrend-lauf")
    def wiederkehrend_lauf():
        """Fällige wiederkehrende Rechnungen erzeugen (Zeitplan-Dienst, stündlich)."""
        from app.services.wiederkehrend import fuehre_aus

        lauf = fuehre_aus()
        print(lauf.text())
        for name, hinweis in lauf.probleme:
            print(f"Hinweis zu {name}: {hinweis}")

    @app.cli.command("export-pruefen")
    @click.argument("archiv", type=click.Path(exists=True, dir_okay=False))
    def export_pruefen(archiv):
        """Ein steuy-Exportarchiv (ZIP) gegen seine Prüfsummen prüfen."""
        from pathlib import Path

        from app.services.export import pruefe_archiv

        probleme = pruefe_archiv(Path(archiv).read_bytes())
        if probleme:
            for zeile in probleme:
                print(f"FEHLER: {zeile}")
            raise SystemExit(1)
        print("Alle Prüfsummen stimmen.")

    @app.cli.command("scan-abruf")
    def scan_abruf():
        """Einmal nach neuen Scans im Scan-Eingang sehen (siehe docs/scanner.md)."""
        from app.services.scaneingang import pruefe_ordner

        print(pruefe_ordner().text())

    @app.cli.command("scan-dienst")
    def scan_dienst():
        """Dauerlauf: alle 30 Sekunden den Scan-Eingang prüfen (Zeitplan-Container)."""
        from app.services.scaneingang import dienst

        dienst()

    @app.cli.command("portal-abgleich")
    def portal_abgleich():
        """Einmal mit dem Kundenportal abgleichen (siehe docs/kundenportal-dienst.md)."""
        from app.services import portalabgleich

        if not portalabgleich.verbunden():
            print("Das Kundenportal ist nicht verbunden oder ausgeschaltet.")
            return
        try:
            print(portalabgleich.gleiche_ab().text())
        except portalabgleich.PortalFehler as fehler:
            raise SystemExit(f"Abgleich fehlgeschlagen: {fehler}") from fehler

    @app.cli.command("portal-dienst")
    def portal_dienst():
        """Dauerlauf: Belege ins Kundenportal schieben, Kundenaktionen abholen."""
        from app.services.portalabgleich import dienst

        dienst()

    @app.cli.command("laufzeit-adresse")
    def laufzeit_adresse():
        """Eingeschränkte Datenbankrolle für den Betrieb anlegen und ihre Adresse ausgeben
        (für scripts/docker-laufzeit.sh, enthält das Passwort der Rolle)."""
        from app.services.datenbankrolle import laufzeit_adresse as adresse

        click.echo(adresse())

    @app.cli.command("passwort-setzen")
    @click.argument("email")
    def passwort_setzen(email):
        """Neues Passwort für ein Konto, z. B. wenn der einzige Admin seins vergessen hat."""
        from sqlalchemy import func, select

        from app.domain.passwort import PasswortZuKurz, hash_passwort, schwaches_passwort
        from app.models import Nutzer
        from app.services.protokoll import protokolliere

        nutzer = db.session.execute(
            select(Nutzer).where(func.lower(Nutzer.email) == email.strip().lower())
        ).scalar_one_or_none()
        if nutzer is None:
            raise click.ClickException(f"Kein Konto mit der E-Mail-Adresse {email}.")
        passwort = click.prompt("Neues Passwort", hide_input=True, confirmation_prompt=True)
        grund = schwaches_passwort(passwort, (nutzer.email, nutzer.name))
        if grund:
            raise click.ClickException(grund)
        try:
            nutzer.passwort_hash = hash_passwort(passwort)
        except PasswortZuKurz as fehler:
            raise click.ClickException(str(fehler)) from fehler
        # Konto zurückholen: laufende Sitzungen und Passkeys enden
        from app.services.passkey import loesche_alle

        entfernt = loesche_alle(nutzer, None)
        nutzer.beende_sitzungen()
        nutzer.vergiss_geraete()
        protokolliere("passwort_auf_server_gesetzt", nutzer_id=nutzer.id)
        db.session.commit()
        click.echo(f"Neues Passwort für {nutzer.email} gesetzt. Anmelden geht ab sofort.")
        click.echo(
            "Alle laufenden Anmeldungen dieses Kontos sind beendet"
            + (f", {entfernt} Passkey(s) entfernt." if entfernt else ".")
        )

    @app.cli.command("erinnerungen")
    def erinnerungen():
        """Wöchentliche Zusammenfassung verschicken (für Cron oder den Zeitplan-Dienst)."""
        from app.services.erinnerung import sende_wochenmails

        print(f"Wochenmails verschickt: {sende_wochenmails()}")

    @app.cli.command("mahnlauf")
    def mahnlauf():
        """Fällige Mahnungen erstellen und verschicken, wenn die Automatik eingeschaltet ist."""
        from sqlalchemy import select

        from app.models import Nutzer
        from app.services.mahnwesen import automatischer_mahnlauf

        admin = (
            db.session.execute(
                select(Nutzer).where(Nutzer.rolle == "admin", Nutzer.aktiv).order_by(Nutzer.id)
            )
            .scalars()
            .first()
        )
        if admin is None:
            print("Kein aktiver Admin.")
            return
        lauf = automatischer_mahnlauf(admin.id)
        print(f"Mahnungen erstellt: {lauf.erstellt}, verschickt: {lauf.verschickt}")
        for zeile in lauf.nicht_verschickt:
            print(f"Nicht verschickt: {zeile}")

    @app.cli.command("shop-abruf")
    def shop_abruf():
        """Bestellungen aus WooCommerce abrufen (für Cron oder den Zeitplan-Dienst)."""
        from sqlalchemy import select

        from app.models import Nutzer
        from app.services.shop import ShopFehler, eingerichtet, synchronisiere

        if not eingerichtet():
            print("Kein Shop verbunden.")
            return
        # Automatische Abrufe laufen im Namen des ersten aktiven Admins (für das Protokoll)
        admin = next(
            n
            for n in db.session.execute(
                select(Nutzer).where(Nutzer.rolle == "admin").order_by(Nutzer.id)
            ).scalars()
            if n.is_active
        )
        try:
            print(synchronisiere(admin.id).text())
        except ShopFehler as fehler:
            print(f"Shop-Abruf fehlgeschlagen: {fehler}")

    return app
