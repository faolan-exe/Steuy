"""Härtung für den Betrieb im offenen Internet: Anfragegröße, Sperren, Sitzungen, Cookies."""

import io
import time

import pytest
from sqlalchemy import func, select, text

from app.models import Anmeldeversuch, Nutzer, Protokoll
from app.services import anmeldung
from tests.conftest import ADMIN_EMAIL, ADMIN_PASSWORT, neuer_nutzer

HTTPS = "https://localhost"


def anmelden(client, email=ADMIN_EMAIL, passwort=ADMIN_PASSWORT, ip="10.0.0.1"):
    return client.post(
        "/anmelden",
        data={"email": email, "passwort": passwort},
        environ_base={"REMOTE_ADDR": ip},
        base_url=HTTPS,
    )


# ---------- Anfragegröße ----------


def test_ohne_anmeldung_nur_kleine_anfragen(client, admin):
    gross = "x" * 1_200_000
    assert client.post("/anmelden", data={"email": gross, "passwort": "x"}).status_code == 413
    assert (
        client.post("/anmelden/passkey", data=gross, content_type="application/json").status_code
        == 413
    )


def test_upload_seite_liest_ohne_anmeldung_keine_grosse_datei(app, client, admin):
    """Das Formular-Sicherheitszeichen wird vor der Anmeldung geprüft und liest dafür die
    ganze Anfrage. Ohne Anmeldung darf das nur bis 1 MB gehen."""
    app.config["WTF_CSRF_ENABLED"] = True
    try:
        antwort = client.post(
            "/belege/hochladen",
            data={"dateien": (io.BytesIO(b"x" * 1_200_000), "a.pdf")},
            content_type="multipart/form-data",
        )
    finally:
        app.config["WTF_CSRF_ENABLED"] = False
    assert antwort.status_code == 413


def test_angemeldet_grosse_uploads_nur_auf_upload_seiten(angemeldet):
    datei = {"dateien": (io.BytesIO(b"%PDF-1.4 " + b"x" * 3_000_000), "gross.pdf")}
    antwort = angemeldet.post("/belege/hochladen", data=datei, content_type="multipart/form-data")
    assert antwort.status_code != 413
    antwort = angemeldet.post("/profil", data={"alt": "x" * 3_000_000})
    assert antwort.status_code == 413


@pytest.mark.parametrize("inhalt", ["[]", "[1, 2]", '"text"', "42", "kein json"])
def test_passkey_anmeldung_mit_unsinn_gibt_sauberen_fehler(client, admin, inhalt):
    antwort = client.post("/anmelden/passkey", data=inhalt, content_type="application/json")
    assert antwort.status_code == 400 and "fehler" in antwort.get_json()


# ---------- Anmeldesperre ----------


@pytest.mark.parametrize(
    ("adresse", "erwartet"),
    [
        ("203.0.113.5", "203.0.113.5"),
        ("2001:db8:1:2:aaaa:bbbb:cccc:dddd", "2001:db8:1:2::/64"),
        ("2001:db8:1:2::1", "2001:db8:1:2::/64"),
        ("::ffff:203.0.113.5", "203.0.113.5"),
        ("fe80::1%eth0", "fe80::/64"),
        ("unsinn", "unsinn"),
        (None, "unbekannt"),
    ],
)
def test_ipv6_zaehlt_als_netz(adresse, erwartet):
    assert anmeldung.adresse_normal(adresse) == erwartet


def test_wechselnde_ipv6_adressen_eines_anschlusses_umgehen_die_sperre_nicht(client, admin):
    for i in range(5):
        anmelden(client, passwort="falsch-falsch", ip=f"2001:db8:1:2::{i + 1}")
    assert anmelden(client, ip="2001:db8:1:2::99").status_code == 429


def test_bekanntes_geraet_laesst_sich_nicht_aussperren(app, admin):
    """Wer die E-Mail-Adresse kennt, konnte das Konto mit 50 Fehlversuchen von vielen Adressen
    für alle sperren. Ein Gerät, das sich schon einmal angemeldet hat, kommt weiter hinein."""
    inhaber = app.test_client()
    assert anmelden(inhaber).status_code == 302
    assert any(c.key == "steuy_geraet" for c in inhaber._cookies.values())
    inhaber.post("/abmelden", base_url=HTTPS)

    angreifer = app.test_client()
    for i in range(60):
        anmelden(angreifer, passwort="falsch-falsch", ip=f"10.9.{i // 4}.{i % 4 + 1}")
    # Ein fremdes Gerät ist jetzt auch von einer frischen Adresse gesperrt …
    assert anmelden(app.test_client(), ip="10.200.0.1").status_code == 429
    # … das bekannte Gerät nicht
    assert anmelden(inhaber, ip="10.200.0.2").status_code == 302


def test_geraete_cookie_ist_kein_freibrief(app, admin):
    """Auch ein bekanntes Gerät hat nur fünf Versuche, und ein gefälschtes Cookie zählt nicht."""
    inhaber = app.test_client()
    anmelden(inhaber)
    inhaber.post("/abmelden", base_url=HTTPS)
    for i in range(5):
        anmelden(
            inhaber, passwort="falsch-falsch", ip=f"10.8.0.{i + 1}"
        )  # Adresse wechseln hilft nicht
    assert anmelden(inhaber, ip="10.8.1.1").status_code == 429

    fremd = app.test_client()
    fremd.set_cookie("steuy_geraet", "gefaelscht.abc.def", domain="localhost", path="/anmelden")
    for i in range(50):
        anmelden(app.test_client(), passwort="falsch-falsch", ip=f"10.7.{i // 4}.{i % 4 + 1}")
    assert anmelden(fremd, ip="10.201.0.1").status_code == 429


def test_eigener_erfolg_gibt_das_durchprobieren_nicht_wieder_frei(app, admin, session):
    """Zähler je Adresse: Ein Erfolg mit dem eigenen Konto setzt ihn nicht zurück."""
    neuer_nutzer(session, "innen@example.de", "mitarbeiter")
    client = app.test_client()
    for i in range(19):
        anmelden(client, email=f"opfer{i}@example.de", passwort="falsch-falsch", ip="10.5.5.5")
    assert anmelden(app.test_client(), email="innen@example.de", ip="10.5.5.5").status_code == 302
    anmelden(client, email="opfer19@example.de", passwort="falsch-falsch", ip="10.5.5.5")
    assert anmelden(client, email="opfer20@example.de", ip="10.5.5.5").status_code == 429


def test_falsche_postleitzahlen_sperren_nicht_die_anmeldung(app, admin):
    with app.app_context():
        from datetime import UTC, datetime

        jetzt = datetime.now(UTC)
        portal = anmeldung.absender_hash("10.6.6.6", bereich="portal")
        for _ in range(25):
            anmeldung._merke(anmeldung._hash("1", "kundenlink"), portal, False, jetzt)
        from app.extensions import db

        db.session.commit()
    assert anmelden(app.test_client(), ip="10.6.6.6").status_code == 302


def test_fehlversuche_fuellen_das_protokoll_nicht(app, admin, session):
    client = app.test_client()
    for i in range(30):
        anmelden(client, email=f"gibtsnicht{i}@example.de", passwort="x", ip=f"10.4.{i}.1")
    for i in range(12):
        anmelden(client, passwort="falsch-falsch", ip=f"10.3.{i}.1")
    zeilen = session.scalars(
        select(Protokoll).where(Protokoll.aktion == "anmeldung_fehlgeschlagen")
    ).all()
    # Für unbekannte Konten nichts, für das echte nur der erste Versuch im Zeitfenster
    assert len(zeilen) == 1 and zeilen[0].nutzer_id == admin.id
    assert session.scalar(select(func.count()).select_from(Anmeldeversuch)) == 42


# ---------- Sitzungen ----------


def test_abmelden_beendet_auch_eine_kopierte_sitzung(app, admin):
    echt = app.test_client()
    anmelden(echt)
    kopie = app.test_client()
    for cookie in echt._cookies.values():
        kopie.set_cookie(cookie.key, cookie.value, domain="localhost", path=cookie.path or "/")
    assert kopie.get("/", base_url=HTTPS).status_code == 200
    echt.post("/abmelden", base_url=HTTPS)
    assert kopie.get("/", base_url=HTTPS).status_code == 302


def test_passwortwechsel_meldet_andere_geraete_ab_dieses_bleibt(app, admin, session):
    hier, dort = app.test_client(), app.test_client()
    anmelden(hier)
    anmelden(dort, ip="10.0.0.2")
    neu = "noch-ein-sicheres-passwort"
    antwort = hier.post(
        "/profil", data={"alt": ADMIN_PASSWORT, "neu": neu, "wiederholen": neu}, base_url=HTTPS
    )
    assert antwort.status_code == 302
    assert hier.get("/profil", base_url=HTTPS).status_code == 200
    assert dort.get("/profil", base_url=HTTPS).status_code == 302


def test_admin_setzt_passwort_zurueck_sitzungen_und_passkeys_enden(app, angemeldet, session):
    from app.models import Passkey

    person = neuer_nutzer(session, "max@example.de", "buchhalter")
    session.add(Passkey(nutzer_id=person.id, name="Fremd", credential_id=b"k1", public_key=b"s"))
    session.commit()
    opfer = app.test_client()
    anmelden(opfer, email="max@example.de", ip="10.0.0.3")
    assert opfer.get("/profil", base_url=HTTPS).status_code == 200
    antwort = angemeldet.post(
        f"/einstellungen/nutzer/{person.id}",
        data={
            "name": person.name,
            "email": person.email,
            "rolle": "buchhalter",
            "aktiv": "y",
            "neues_passwort": "ganz-neues-passwort-42",
        },
    )
    assert antwort.status_code == 302
    assert opfer.get("/profil", base_url=HTTPS).status_code == 302
    assert session.scalar(select(func.count()).select_from(Passkey)) == 0


def test_anmeldung_endet_nach_hoechstdauer(app, admin, monkeypatch):
    client = app.test_client()
    anmelden(client)
    assert client.get("/", base_url=HTTPS).status_code == 200
    echt = time.time
    # Jeden Tag benutzt (kein Leerlauf), aber nach sieben Tagen ist Schluss
    for tag in range(1, 8):
        monkeypatch.setattr(time, "time", lambda tag=tag: echt() + tag * 86400 - 3600 * (tag < 7))
        if tag < 7:
            monkeypatch.setitem(app.config, "LEERLAUF_STUNDEN", 0)
            assert client.get("/", base_url=HTTPS).status_code == 200
    monkeypatch.setattr(time, "time", lambda: echt() + 7 * 86400 + 60)
    antwort = client.get("/", base_url=HTTPS)
    assert antwort.status_code == 302 and "/anmelden" in antwort.headers["Location"]


def test_alte_sitzung_ohne_stand_gilt_weiter_bis_zum_ersten_abmelden(app, admin, session):
    """Sitzungen von vor dem Update tragen nur die Kontonummer. Sie laufen weiter."""
    client = app.test_client()
    with client.session_transaction(base_url=HTTPS) as sitzung:
        sitzung["_user_id"] = str(admin.id)
        sitzung["_fresh"] = True
    assert client.get("/", base_url=HTTPS).status_code == 200
    session.get(Nutzer, admin.id).beende_sitzungen()
    session.commit()
    assert client.get("/", base_url=HTTPS).status_code == 302


@pytest.mark.parametrize("kennung", ["abc", "1.x", "", "1.2.3", "999999.0"])
def test_unsinnige_sitzungskennung_ist_einfach_abgemeldet(app, admin, kennung):
    client = app.test_client()
    with client.session_transaction(base_url=HTTPS) as sitzung:
        sitzung["_user_id"] = kennung
    assert client.get("/", base_url=HTTPS).status_code == 302


# ---------- Cookie ----------


def test_cookie_ueber_https_nur_verschluesselt(app, admin):
    antwort = anmelden(app.test_client())
    sitzung = next(c for c in antwort.headers.getlist("Set-Cookie") if c.startswith("session="))
    assert "Secure" in sitzung and "HttpOnly" in sitzung and "SameSite=Lax" in sitzung
    geraet = next(c for c in antwort.headers.getlist("Set-Cookie") if c.startswith("steuy_geraet="))
    assert "Secure" in geraet and "HttpOnly" in geraet and "Path=/anmelden" in geraet


def test_cookie_im_eigenen_netz_ueber_http_funktioniert(app, admin):
    client = app.test_client()
    antwort = client.post("/anmelden", data={"email": ADMIN_EMAIL, "passwort": ADMIN_PASSWORT})
    sitzung = next(c for c in antwort.headers.getlist("Set-Cookie") if c.startswith("session="))
    assert "Secure" not in sitzung
    assert client.get("/").status_code == 200


def test_cookie_einstellung_leer_heisst_automatisch(monkeypatch):
    import importlib

    from app import config

    for umgebung, erwartet in [
        ({"SESSION_COOKIE_SECURE": "", "BASIS_URL": "https://b.example"}, True),
        ({"SESSION_COOKIE_SECURE": "", "BASIS_URL": ""}, False),
        ({"SESSION_COOKIE_SECURE": "1", "BASIS_URL": ""}, True),
        ({"SESSION_COOKIE_SECURE": "0", "BASIS_URL": "https://b.example"}, False),
    ]:
        for name, wert in umgebung.items():
            monkeypatch.setenv(name, wert)
        assert importlib.reload(config).Config.SESSION_COOKIE_SECURE is erwartet
    monkeypatch.undo()
    importlib.reload(config)


# ---------- Passwort bestätigen vor heiklen Änderungen ----------


def test_passkey_und_zwei_faktor_brauchen_frische_bestaetigung(app, admin, monkeypatch):
    client = app.test_client()
    anmelden(client)
    echt = time.time
    monkeypatch.setattr(time, "time", lambda: echt() + 1200)  # 20 Minuten nach der Anmeldung
    antwort = client.post("/profil/passkeys/optionen", base_url=HTTPS)
    assert antwort.status_code == 403 and "/profil/bestaetigen" in antwort.get_json()["bestaetigen"]
    assert (
        client.post("/profil/passkeys", json={"credential": {}}, base_url=HTTPS).status_code == 403
    )
    antwort = client.get("/profil/zwei-faktor", base_url=HTTPS)
    assert antwort.status_code == 302 and "/profil/bestaetigen" in antwort.headers["Location"]
    antwort = client.get("/profil/zwei-faktor/mail", base_url=HTTPS)
    assert antwort.status_code == 302 and "/profil/bestaetigen" in antwort.headers["Location"]

    # Falsches Passwort hilft nicht, das richtige schaltet für kurze Zeit frei
    falsch = client.post("/profil/bestaetigen", data={"passwort": "falsch-falsch"}, base_url=HTTPS)
    assert "stimmt nicht" in falsch.get_data(as_text=True)
    assert client.post("/profil/passkeys/optionen", base_url=HTTPS).status_code == 403
    richtig = client.post(
        "/profil/bestaetigen?weiter=/profil/zwei-faktor",
        data={"passwort": ADMIN_PASSWORT},
        base_url=HTTPS,
    )
    assert richtig.status_code == 302 and richtig.headers["Location"].endswith(
        "/profil/zwei-faktor"
    )
    assert client.get("/profil/zwei-faktor", base_url=HTTPS).status_code == 200
    assert client.post("/profil/passkeys/optionen", base_url=HTTPS).status_code == 200


def test_passwortbestaetigung_laesst_sich_nicht_durchprobieren(app, admin):
    client = app.test_client()
    anmelden(client)
    for _ in range(5):
        client.post("/profil/bestaetigen", data={"passwort": "falsch-falsch"}, base_url=HTTPS)
    antwort = client.post("/profil/bestaetigen", data={"passwort": ADMIN_PASSWORT}, base_url=HTTPS)
    assert antwort.status_code == 429


def test_bestaetigung_leitet_nicht_auf_fremde_seite(app, admin):
    client = app.test_client()
    anmelden(client)
    antwort = client.post(
        "/profil/bestaetigen?weiter=//boese.example",
        data={"passwort": ADMIN_PASSWORT, "weiter": "//boese.example"},
        base_url=HTTPS,
    )
    assert antwort.status_code == 302 and "boese.example" not in antwort.headers["Location"]


def test_admin_sieht_und_entfernt_passkeys(angemeldet, session):
    from app.models import Passkey

    person = neuer_nutzer(session, "max@example.de", "buchhalter")
    schluessel = Passkey(
        nutzer_id=person.id, name="Unbekanntes Handy", credential_id=b"k2", public_key=b"s"
    )
    session.add(schluessel)
    session.commit()
    seite = angemeldet.get(f"/einstellungen/nutzer/{person.id}").get_data(as_text=True)
    assert "Unbekanntes Handy" in seite and "Passkeys von" in seite
    adresse = f"/einstellungen/nutzer/{person.id}/passkeys/{schluessel.id}/loeschen"
    assert angemeldet.post(adresse).status_code == 302
    assert session.scalar(select(func.count()).select_from(Passkey)) == 0
    # Nur über das passende Konto
    assert angemeldet.post(adresse).status_code == 302  # schon weg: Meldung, kein Fehler


def test_passkeys_anderer_entfernen_nur_admins(app, session, admin):
    from app.models import Passkey

    person = neuer_nutzer(session, "max@example.de", "buchhalter")
    schluessel = Passkey(nutzer_id=admin.id, name="A", credential_id=b"k3", public_key=b"s")
    session.add(schluessel)
    session.commit()
    client = app.test_client()
    anmelden(client, email=person.email, ip="10.0.0.4")
    adresse = f"/einstellungen/nutzer/{admin.id}/passkeys/{schluessel.id}/loeschen"
    assert client.post(adresse, base_url=HTTPS).status_code == 403


# ---------- Datenbankrolle ----------


def test_laufzeitrolle_darf_nur_zeilen_lesen_und_schreiben(app, session):
    from app.extensions import db
    from app.services.datenbankrolle import laufzeit_passwort, lege_rolle_an

    rolle = "steuy_test_laufzeit"
    with app.app_context():
        darf = db.session.execute(
            text("SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user")
        ).scalar()
        if not darf:
            pytest.skip("Die Test-Datenbankrolle darf keine Rollen anlegen")
        with db.engine.begin() as verbindung:
            lege_rolle_an(verbindung, rolle, laufzeit_passwort("geheim"))
            lege_rolle_an(
                verbindung, rolle, laufzeit_passwort("geheim")
            )  # zweiter Lauf: kein Fehler

            def recht(tabelle, art):
                return verbindung.execute(
                    text("SELECT has_table_privilege(:r, :t, :a)"),
                    {"r": rolle, "t": tabelle, "a": art},
                ).scalar()

            try:
                for art in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                    assert recht("rechnung", art)
                for art in ("TRUNCATE", "TRIGGER", "REFERENCES"):
                    assert not recht("protokoll", art) and not recht("rechnung", art)
                assert recht("alembic_version", "SELECT") and not recht("alembic_version", "UPDATE")
                eigenschaften = verbindung.execute(
                    text(
                        "SELECT rolsuper, rolcreatedb, rolcreaterole, rolbypassrls "
                        "FROM pg_roles WHERE rolname = :r"
                    ),
                    {"r": rolle},
                ).one()
                assert not any(eigenschaften)
                # Nicht Eigentümer: Nur der darf Schutz-Trigger abschalten oder Tabellen ändern
                eigentuemer = verbindung.execute(
                    text("SELECT count(*) FROM pg_tables WHERE tableowner = :r"), {"r": rolle}
                ).scalar()
                assert eigentuemer == 0
                assert not verbindung.execute(
                    text("SELECT has_schema_privilege(:r, 'public', 'CREATE')"), {"r": rolle}
                ).scalar()
            finally:
                verbindung.execute(text(f"DROP OWNED BY {rolle}"))
                verbindung.execute(text(f"DROP ROLE {rolle}"))


@pytest.mark.parametrize(
    ("rolle", "passwort"),
    [("steuy; DROP TABLE x", "ab" * 16), ("Steuy", "ab" * 16), ("steuy_app", "x' OR '1"), ("", "")],
)
def test_rollenname_und_passwort_werden_geprueft(app, rolle, passwort):
    from app.extensions import db
    from app.services.datenbankrolle import lege_rolle_an

    with app.app_context(), db.engine.begin() as verbindung, pytest.raises(ValueError):
        lege_rolle_an(verbindung, rolle, passwort)


def test_datenbankadresse_aus_datei(monkeypatch, tmp_path):
    import importlib

    from app import config

    datei = tmp_path / "datenbank"
    datei.write_text("postgresql+psycopg://steuy_app:abc@db:5432/steuy\n")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL_DATEI", str(datei))
    assert importlib.reload(config).Config.SQLALCHEMY_DATABASE_URI.startswith(
        "postgresql+psycopg://steuy_app:"
    )
    monkeypatch.setenv("DATABASE_URL_DATEI", str(tmp_path / "fehlt"))
    with pytest.raises(RuntimeError, match="vorbereitung"):
        importlib.reload(config)
    monkeypatch.undo()
    importlib.reload(config)


def test_laufzeitadresse_ohne_passwort_bleibt_wie_eingestellt(app):
    from app.services.datenbankrolle import laufzeit_adresse

    with app.app_context():
        assert laufzeit_adresse() == app.config["SQLALCHEMY_DATABASE_URI"]


# ---------- Rechte passen zu dem, was eine Seite tut ----------


def _als(app, session, rolle, email="rolle@example.de"):
    neuer_nutzer(session, email, rolle)
    client = app.test_client()
    anmelden(client, email=email, ip="10.0.0.9")
    return client


def test_archivimport_braucht_alle_rechte_die_er_nutzt(app, admin, session):
    """Der Lexware-Import legt Kontakte, Buchungen und Zahlungen an. Nur „Buchen“ reicht nicht."""
    from app.domain.rollen import Recht
    from app.models import Rollenrecht

    for recht in (Recht.BUCHEN,):
        session.add(Rollenrecht(rolle="mitarbeiter", recht=recht.value))
    session.commit()
    client = _als(app, session, "mitarbeiter")
    with app.app_context():
        from app.services.rechte import darf

        person = session.scalar(select(Nutzer).where(Nutzer.email == "rolle@example.de"))
        # Gegenprobe: Das Recht zum Buchen hat die Rolle, es fehlt nur das für Zahlungen
        assert darf(person, Recht.BUCHEN) and not darf(person, Recht.ZAHLUNGEN)
    assert client.get("/import/archiv", base_url=HTTPS).status_code == 403
    assert client.post("/import/archiv", data={}, base_url=HTTPS).status_code == 403


def test_kontakt_fuer_fremden_entwurf_braucht_entwurfsrecht(app, admin, session):
    from app.services.rechnungen import neuer_entwurf

    with app.app_context():
        entwurf_id = neuer_entwurf(admin.id).id
    client = _als(app, session, "steuerberater")
    assert client.get(f"/kontakte/neu?fuer={entwurf_id}", base_url=HTTPS).status_code == 403


# ---------- Gespeicherte Zugangsdaten folgen keinem neuen Server ----------


@pytest.fixture
def shop_verbunden(app, session, admin):
    from app.models import Gewerbe
    from app.services.geheimnis import verschluessele

    with app.app_context():
        gewerbe = session.get(Gewerbe, 1)
        gewerbe.shop_url = "https://shop.example.de"
        gewerbe.shop_schluessel = verschluessele("ck_geheim")
        gewerbe.shop_geheimnis = verschluessele("cs_geheim")
        session.commit()
    return gewerbe


def test_neue_shop_adresse_braucht_neue_schluessel(angemeldet, shop_verbunden, session):
    leer = {"shop_schluessel": "", "shop_geheimnis": ""}  # so schickt sie der Browser mit
    antwort = angemeldet.post(
        "/einstellungen/shop", data={"shop_url": "https://boese.example", **leer}
    )
    assert "Consumer Key und Consumer Secret neu eingeben" in antwort.get_data(as_text=True)
    session.refresh(shop_verbunden)
    assert shop_verbunden.shop_url == "https://shop.example.de"
    # Mit neuen Schlüsseln geht der Wechsel, ein anderer Pfad auf demselben Server auch ohne
    assert (
        angemeldet.post(
            "/einstellungen/shop", data={"shop_url": "https://shop.example.de/laden", **leer}
        ).status_code
        == 302
    )
    antwort = angemeldet.post(
        "/einstellungen/shop",
        data={"shop_url": "https://neu.example", "shop_schluessel": "a", "shop_geheimnis": "b"},
    )
    assert antwort.status_code == 302


@pytest.mark.parametrize(
    "adresse", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1", "100.64.0.1"]
)
def test_shop_abruf_geht_nicht_ins_eigene_netz(app, monkeypatch, adresse):
    from app.services import shop

    monkeypatch.setattr(
        shop.socket, "getaddrinfo", lambda host, port: [(None, None, None, "", (adresse, 0))]
    )
    with app.app_context():
        with pytest.raises(shop.ShopFehler, match="eigene Netz"):
            shop.pruefe_ziel("shop.example.de")
        monkeypatch.setitem(app.config, "SHOP_INTERN", True)
        shop.pruefe_ziel("shop.example.de")


def test_shop_abruf_ins_internet_erlaubt(app, monkeypatch):
    from app.services import shop

    monkeypatch.setattr(
        shop.socket,
        "getaddrinfo",
        lambda host, port: [(None, None, None, "", ("93.184.215.14", 0))],
    )
    with app.app_context():
        shop.pruefe_ziel("shop.example.de")


def test_shop_abruf_folgt_keiner_weiterleitung(app, shop_verbunden, monkeypatch):
    """Eine Weiterleitung würde die Schlüssel an einen anderen Server schicken."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from app.services import shop

    gesehen = []

    class Umleiter(BaseHTTPRequestHandler):
        def do_GET(self):
            gesehen.append((self.path, self.headers.get("Authorization")))
            if self.path.startswith("/intern"):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"[]")
                return
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/intern")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Umleiter)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with app.app_context():
            from app.extensions import db
            from app.models import Gewerbe

            db.session.get(Gewerbe, 1).shop_url = f"http://localhost:{server.server_port}"
            monkeypatch.setitem(app.config, "SHOP_INTERN", True)
            with pytest.raises(shop.ShopFehler, match="leitet auf eine andere Adresse"):
                shop.teste_verbindung()
            db.session.rollback()
    finally:
        server.shutdown()
    assert len(gesehen) == 1 and not gesehen[0][0].startswith("/intern")


def test_neuer_mailserver_braucht_das_passwort_neu(angemeldet, session, admin, app):
    from app.models import Gewerbe
    from app.services.geheimnis import verschluessele

    with app.app_context():
        gewerbe = session.get(Gewerbe, 1)
        gewerbe.smtp_server, gewerbe.smtp_port = "smtp.example.de", 587
        gewerbe.smtp_verschluesselung, gewerbe.smtp_benutzer = "starttls", "ich"
        gewerbe.mail_absender = "rechnung@werkstatt.example"
        gewerbe.smtp_passwort = verschluessele("mail-geheim")
        session.commit()
    daten = {
        "smtp_server": "boese.example",
        "smtp_port": "587",
        "smtp_verschluesselung": "starttls",
        "smtp_benutzer": "ich",
        "mail_absender": "rechnung@werkstatt.example",
        "smtp_passwort": "",  # so schickt es der Browser mit
    }
    antwort = angemeldet.post("/einstellungen/email", data=daten)
    assert "bitte das Passwort neu eingeben" in antwort.get_data(as_text=True)
    session.refresh(gewerbe)
    assert gewerbe.smtp_server == "smtp.example.de"
    # Mit Passwort geht der Wechsel, ohne Wechsel des Servers bleibt das Passwort wie bisher
    assert (
        angemeldet.post("/einstellungen/email", data={**daten, "smtp_passwort": "neu"}).status_code
        == 302
    )
    daten["smtp_server"], daten["smtp_benutzer"] = "boese.example", "anderer"
    assert angemeldet.post("/einstellungen/email", data=daten).status_code == 302


def test_fehlende_schluesselfelder_verschluesseln_nichts_doppelt(angemeldet, shop_verbunden, app):
    """Fehlt ein Schlüsselfeld in der Anfrage, bleibt der gespeicherte Schlüssel, wie er ist."""
    from app.services.geheimnis import entschluessele

    antwort = angemeldet.post("/einstellungen/shop", data={"shop_url": "https://boese.example"})
    assert "neu eingeben" in antwort.get_data(as_text=True)
    assert angemeldet.post(
        "/einstellungen/shop", data={"shop_url": "https://shop.example.de"}
    ).status_code in (200, 302)
    with app.app_context():
        from app.extensions import db
        from app.models import Gewerbe

        assert entschluessele(db.session.get(Gewerbe, 1).shop_schluessel) == "ck_geheim"


# ---------- Kleinere Punkte ----------


@pytest.mark.parametrize(
    "name",
    [
        "Rechnung\"; filename*=UTF-8''boese.exe",
        "Rechnung\r\nSet-Cookie: x=1",
        "Angebot – „Hochzeit“ für 100 €",
        "../../etc/passwd",
        "",
        "Größe Ärger.pdf",
    ],
)
def test_dateiname_in_der_kopfzeile_ist_immer_gueltig(name):
    from app.web.download import kopfzeile

    zeile = kopfzeile(name, herunterladen=True)
    zeile.encode("latin-1")  # sonst lehnt der Webserver die Antwort ab
    assert "\r" not in zeile and "\n" not in zeile
    assert zeile.count('"') == 2 and zeile.startswith('attachment; filename="')
    assert zeile.count("filename*=") == 1 and "/" not in zeile.split("filename*=")[1]


def test_pdf_mit_sonderzeichen_im_titel_laesst_sich_oeffnen(app, angemeldet, admin, session):
    from app.models import Rechnung
    from tests.test_kundenportal import neuer_entwurf  # noqa: F401
    from tests.test_rechnungen import speichern

    with app.app_context():
        from app.models import Kontakt
        from app.services.kontakte import lege_kontakt_an

        kunde = lege_kontakt_an(
            {
                "art": "firma",
                "firmenname": "Muster GmbH",
                "typ": "kunde",
                "strasse": "Weg 1",
                "plz": "50667",
                "ort": "Köln",
                "land": "Deutschland",
            },
            admin.id,
        )
        kunde_id = kunde.id
    entwurf = neuer_entwurf(admin.id)
    kunde = session.get(Kontakt, kunde_id)
    speichern(angemeldet, entwurf, kunde, titel='Rechnung – „Sommer“ "2026"')
    antwort = angemeldet.get(f"/rechnungen/{entwurf.id}/pdf")
    assert antwort.status_code == 200 and antwort.data.startswith(b"%PDF")
    antwort.headers["Content-Disposition"].encode("latin-1")
    assert session.get(Rechnung, entwurf.id) is not None


def test_euer_csv_fuehrt_keine_formeln_aus(app):
    from app.services.export import _zelle

    assert _zelle('=HYPERLINK("https://boese.example";"Klick")').startswith("'=")
    assert _zelle("+49 221 1234").startswith("'+") and _zelle("-12,50") == "-12,50"
    quelle = (__import__("pathlib").Path(app.root_path) / "web" / "auswertung.py").read_text()
    assert "_zelle(p.text)" in quelle


def test_datev_text_ohne_fuehrende_formelzeichen():
    from app.domain.datev import _text

    assert _text('=HYPERLINK("x")', 60) == "\"HYPERLINK('x')\""
    assert _text("-Rabatt", 60) == '"Rabatt"' and _text("Büro\tbedarf", 60) == '"Büro bedarf"'
    assert _text("Normal - mit Strich", 60) == '"Normal - mit Strich"'


def test_suche_begrenzt_laenge_und_wortzahl(app, admin):
    from app.services import suche

    with app.app_context():
        assert isinstance(suche.suche("a " * 500 + "x" * 5000), dict)
    quelle = suche.suche.__code__.co_consts
    assert suche.MAX_WOERTER == 6 and suche.MAX_ZEICHEN == 100 and quelle is not None


def test_zahlungsdatum_am_schalttag_wirft_keinen_fehler():
    from datetime import date

    from app.domain.zahlung import _ein_jahr_vorher

    assert _ein_jahr_vorher(date(2028, 2, 29)) == date(2027, 2, 28)
    assert _ein_jahr_vorher(date(2027, 3, 1)) == date(2026, 3, 1)


def test_kopfzeilen_ohne_einbetten_fremder_objekte_und_ohne_suchmaschinen(client, admin):
    antwort = client.get("/anmelden")
    assert "object-src 'none'" in antwort.headers["Content-Security-Policy"]
    assert antwort.headers["X-Robots-Tag"] == "noindex, nofollow"
    assert antwort.headers["X-Content-Type-Options"] == "nosniff"


def test_unbekannter_kundenlink_ohne_logo(app, client, admin, session):
    from app.models import Gewerbe

    gewerbe = session.get(Gewerbe, 1)
    gewerbe.oeffentliche_adresse = "https://rechnung.musterwerkstatt.example"
    session.commit()
    seite = client.get("/k/gibt-es-nicht")
    assert seite.status_code == 404 and "data:image" not in seite.get_data(as_text=True)
    assert len(seite.data) < 5000


# ---------- Betriebsprüfung für Admins ----------


def _titel(app, **anfrage):
    from app.services import betriebspruefung

    with app.test_request_context("/einstellungen/update", **anfrage):
        return [h.titel for h in betriebspruefung.hinweise()]


def test_betriebspruefung_ohne_auffaelligkeiten(app, admin, monkeypatch):
    monkeypatch.setitem(app.config, "SECRET_KEY", "x" * 40)
    assert _titel(app) == []


def test_betriebspruefung_meldet_veralteten_webserver(app, admin, monkeypatch, tmp_path):
    monkeypatch.setitem(app.config, "SECRET_KEY", "x" * 40)
    monkeypatch.setitem(app.config, "UPDATE_VERZEICHNIS", str(tmp_path))
    assert any("Webserver" in t for t in _titel(app))  # noch nie eingerichtet
    (tmp_path / "webserver-stand").write_text("1\n")
    assert _titel(app) == []
    (tmp_path / "webserver-stand").write_text("0\n")
    assert any("Webserver" in t for t in _titel(app))
    # Kein nginx von steuy oder eine eigene Einrichtung: kein Hinweis, er träfe nicht zu
    for marke in ("kein", "eigen"):
        (tmp_path / "webserver-stand").write_text(marke + "\n")
        assert _titel(app) == []


def test_betriebspruefung_ohne_hinweis_bei_reinem_docker(app, admin, monkeypatch, tmp_path):
    """Der Update-Ordner ist dort nicht beschreibbar (kein Update-Dienst, kein nginx von steuy)."""
    import os

    monkeypatch.setitem(app.config, "SECRET_KEY", "x" * 40)
    monkeypatch.setitem(app.config, "UPDATE_VERZEICHNIS", str(tmp_path))
    os.chmod(tmp_path, 0o555)
    try:
        if os.access(tmp_path, os.W_OK):
            pytest.skip("läuft als root: Der Ordner ist immer beschreibbar")
        assert _titel(app) == []
    finally:
        os.chmod(tmp_path, 0o755)


def test_betriebspruefung_meldet_zu_hohe_proxy_anzahl(app, admin, monkeypatch):
    monkeypatch.setitem(app.config, "SECRET_KEY", "x" * 40)
    monkeypatch.setitem(app.config, "PROXY_ANZAHL", 2)
    titel = _titel(app, headers={"X-Forwarded-For": "203.0.113.9"})
    assert any("PROXY_ANZAHL ist höher" in t for t in titel)
    assert _titel(app, headers={"X-Forwarded-For": "203.0.113.9, 10.0.0.2"}) == []


def test_betriebspruefung_meldet_unbekannten_proxy_und_kurzen_schluessel(app, admin, monkeypatch):
    monkeypatch.setitem(app.config, "SECRET_KEY", "kurz-aber-ueber-16-zeichen")
    monkeypatch.setitem(app.config, "PROXY_ANZAHL", 0)
    titel = _titel(app, headers={"X-Forwarded-For": "203.0.113.9"})
    assert any("Reverse Proxy" in t for t in titel) and any("SECRET_KEY" in t for t in titel)
    monkeypatch.setitem(app.config, "BASIS_URL", "https://buchhaltung.example")
    titel = _titel(app, headers={"X-Forwarded-For": "203.0.113.9"})
    assert any("verschlüsselte Verbindung" in t for t in titel)


def test_update_seite_zeigt_pruefung_und_sicht(angemeldet, app, monkeypatch, tmp_path):
    monkeypatch.setitem(app.config, "UPDATE_VERZEICHNIS", str(tmp_path))
    seite = angemeldet.get("/einstellungen/update").get_data(as_text=True)
    assert "Sicherheit: bitte prüfen" in seite and "sh scripts/webserver-einrichten.sh" in seite
    assert "So sieht steuy dich gerade" in seite and "127.0.0.1" in seite


def test_zu_kurzer_schluessel_startet_nicht():
    from app import create_app
    from app.config import Config

    class Kurz(Config):
        SECRET_KEY = "zu-kurz"
        TESTING = False

    with pytest.raises(RuntimeError, match="zu kurz"):
        create_app(Kurz)


def test_langer_dateiname_behaelt_die_endung():
    from app.web.download import MAX_LAENGE, sauberer_name

    name = sauberer_name("Rechnung " + "sehr langer Titel " * 20 + "-RE0001.pdf")
    assert len(name) <= MAX_LAENGE and name.endswith(".pdf")
    assert sauberer_name("x" * 300) == "x" * MAX_LAENGE
    # Zeichen, die die Leserichtung umdrehen, könnten eine falsche Endung vortäuschen
    assert "\u202e" not in sauberer_name("Rechnung\u202efdp.exe")


# ---------- Runde 2: Funde der Gegenprüfung ----------


def test_zaehler_haben_getrennte_bereiche(app, admin):
    """Über das E-Mail-Feld der Anmeldung ließen sich fremde Zähler füllen, z. B. mit
    „zweiter-faktor:opfer@…“. Jeder Zähler hat jetzt seinen eigenen Bereich."""
    with app.app_context():
        h = anmeldung._hash
        assert h(f"zweiter-faktor:{ADMIN_EMAIL}", anmeldung.B_ANMELDUNG) != h(
            ADMIN_EMAIL, anmeldung.B_ZWEITER_FAKTOR
        )
        assert h(f"bestaetigung:{ADMIN_EMAIL}", anmeldung.B_ANMELDUNG) != h(
            ADMIN_EMAIL, anmeldung.B_BESTAETIGUNG
        )
        assert h("kundenlink:1", anmeldung.B_ANMELDUNG) != h("1", "kundenlink")
        # Auch mit dem Trennzeichen in der Eingabe trifft man keinen anderen Bereich
        assert h(f"\x00{ADMIN_EMAIL}", "") != h(ADMIN_EMAIL, "")


def test_fremde_koennen_die_passwortbestaetigung_nicht_sperren(app, admin):
    angreifer = app.test_client()
    for i in range(6):
        anmelden(
            angreifer, email=f"bestaetigung:{ADMIN_EMAIL}", passwort="x", ip=f"10.11.0.{i + 1}"
        )
    inhaber = app.test_client()
    anmelden(inhaber)
    antwort = inhaber.post("/profil/bestaetigen", data={"passwort": ADMIN_PASSWORT}, base_url=HTTPS)
    assert antwort.status_code == 302


@pytest.mark.parametrize("email", ["a\x00b@example.de", "x" * 5000, "a@b.de\r\nX: y"])
def test_anmeldung_mit_unsinniger_adresse_gibt_keinen_serverfehler(client, admin, email):
    antwort = client.post("/anmelden", data={"email": email, "passwort": "irgendwas"})
    assert antwort.status_code in (200, 413)


def test_passwortwechsel_macht_bekannte_geraete_unbekannt(app, admin, session):
    """Ein Geräte-Cookie aus der Zeit vor dem Passwortwechsel gibt keine Ausnahme mehr."""
    alt = app.test_client()
    anmelden(alt)
    neu = "noch-ein-sicheres-passwort"
    alt.post(
        "/profil", data={"alt": ADMIN_PASSWORT, "neu": neu, "wiederholen": neu}, base_url=HTTPS
    )
    alt.post("/abmelden", base_url=HTTPS)
    for i in range(50):
        anmelden(app.test_client(), passwort="falsch-falsch", ip=f"10.12.{i // 4}.{i % 4 + 1}")
    # Das alte Gerät ist jetzt wie jedes andere gesperrt
    assert anmelden(alt, passwort=neu, ip="10.202.0.1").status_code == 429


def test_viele_bekannte_geraete_haben_zusammen_eine_grenze(app, admin, monkeypatch):
    monkeypatch.setattr(anmeldung, "MAX_GERAETE_JE_KONTO", 8)
    geraete = []
    for i in range(3):
        client = app.test_client()
        anmelden(client, ip=f"10.13.0.{i + 1}")
        client.post("/abmelden", base_url=HTTPS)
        geraete.append(client)
    for client in geraete[:2]:
        for _ in range(4):
            anmelden(client, passwort="falsch-falsch")
    assert anmelden(geraete[2]).status_code == 429


def test_profilformulare_sind_kein_passwort_orakel(app, admin):
    client = app.test_client()
    anmelden(client)
    for _ in range(5):
        client.post(
            "/profil/zwei-faktor/deaktivieren", data={"passwort": "geraten"}, base_url=HTTPS
        )
    antwort = client.post(
        "/profil/zwei-faktor/deaktivieren",
        data={"passwort": ADMIN_PASSWORT},
        base_url=HTTPS,
        follow_redirects=True,
    )
    assert "Zu viele falsche Passwörter" in antwort.get_data(as_text=True)
    neu = "noch-ein-sicheres-passwort"
    antwort = client.post(
        "/profil", data={"alt": ADMIN_PASSWORT, "neu": neu, "wiederholen": neu}, base_url=HTTPS
    )
    assert "Zu viele falsche Passwörter" in antwort.get_data(as_text=True)


def test_nutzerverwaltung_braucht_frische_bestaetigung(app, admin, session, monkeypatch):
    client = app.test_client()
    anmelden(client)
    echt = time.time
    monkeypatch.setattr(time, "time", lambda: echt() + 1200)
    daten = {
        "name": "Neu",
        "email": "neu@example.de",
        "rolle": "admin",
        "passwort": "ganz-neues-passwort-42",
    }
    antwort = client.post("/einstellungen/nutzer", data=daten, base_url=HTTPS)
    assert antwort.status_code == 302 and "/profil/bestaetigen" in antwort.headers["Location"]
    assert session.scalar(select(func.count()).select_from(Nutzer)) == 1
    for pfad in (
        f"/einstellungen/nutzer/{admin.id}",
        f"/einstellungen/nutzer/{admin.id}/zwei-faktor-zuruecksetzen",
        "/einstellungen/rechte",
        "/einstellungen/zwei-faktor-pflicht",
    ):
        antwort = client.post(pfad, data={}, base_url=HTTPS)
        assert antwort.status_code == 302 and "/profil/bestaetigen" in antwort.headers["Location"]
    # Lesen geht weiter ohne Bestätigung
    assert client.get("/einstellungen/nutzer", base_url=HTTPS).status_code == 200


def test_eigenes_konto_nicht_ueber_die_nutzerverwaltung_zuruecksetzen(angemeldet, admin, session):
    """An einem offenen Rechner ließ sich so das eigene Passwort ohne das alte ersetzen."""
    alter_hash = session.get(Nutzer, admin.id).passwort_hash
    antwort = angemeldet.post(
        f"/einstellungen/nutzer/{admin.id}",
        data={
            "name": admin.name,
            "email": admin.email,
            "rolle": "admin",
            "aktiv": "y",
            "neues_passwort": "ganz-neues-passwort-42",
        },
    )
    assert "änderst du im Profil" in antwort.get_data(as_text=True)
    session.expire_all()
    assert session.get(Nutzer, admin.id).passwort_hash == alter_hash
    antwort = angemeldet.post(f"/einstellungen/nutzer/{admin.id}/zwei-faktor-zuruecksetzen")
    assert antwort.status_code == 302 and antwort.headers["Location"].endswith("/profil")


def test_alte_sitzung_gilt_nicht_als_frisch_angemeldet(app, admin):
    client = app.test_client()
    with client.session_transaction(base_url=HTTPS) as sitzung:
        sitzung["_user_id"] = str(admin.id)
    assert client.get("/", base_url=HTTPS).status_code == 200
    assert client.post("/profil/passkeys/optionen", base_url=HTTPS).status_code == 403


def test_zweiter_schritt_endet_wenn_das_passwort_geaendert_wurde(app, admin, session):
    import pyotp

    from app.services.geheimnis import verschluessele

    with app.app_context():
        person = session.get(Nutzer, admin.id)
        person.totp_geheimnis = verschluessele(pyotp.random_base32())
        person.totp_aktiv = True
        session.commit()
    client = app.test_client()
    assert "/anmelden/code" in anmelden(client).headers["Location"]
    session.get(Nutzer, admin.id).beende_sitzungen()
    session.commit()
    antwort = client.get("/anmelden/code", base_url=HTTPS)
    assert antwort.status_code == 302 and antwort.headers["Location"].endswith("/anmelden")


def test_widerrufene_sitzung_bekommt_keine_grossen_uploads(app, admin, session):
    app.config["WTF_CSRF_ENABLED"] = True
    try:
        client = app.test_client()
        with client.session_transaction(base_url=HTTPS) as sitzung:
            sitzung["_user_id"] = f"{admin.id}.99"  # alter Stand: nicht mehr gültig
        antwort = client.post(
            "/belege/hochladen",
            data={"dateien": (io.BytesIO(b"x" * 1_200_000), "a.pdf")},
            content_type="multipart/form-data",
            base_url=HTTPS,
        )
    finally:
        app.config["WTF_CSRF_ENABLED"] = False
    assert antwort.status_code == 413


def test_csv_import_zweiter_schritt_nimmt_grosse_listen(angemeldet):
    import base64

    zeilen = "Name;Ort\n" + "".join(f"Kunde {i};Köln\n" for i in range(60000))
    daten = base64.b64encode(zeilen.encode("utf-8-sig")).decode()
    assert len(daten) > 1_200_000
    antwort = angemeldet.post(
        "/import/ausfuehren", data={"art": "kontakte", "typ": "kunde", "daten": daten}
    )
    assert antwort.status_code != 413


def test_einrichtungscode_gilt_immer_wenn_er_gesetzt_ist(app, client, session):
    """Hinter einem Proxy, der nichts über den Besucher meldet, sieht jeder aus wie ein Rechner
    aus dem eigenen Netz. Ist ein Code gesetzt, wird er deshalb auch von innen verlangt."""
    app.config["EINRICHTUNGS_CODE"] = "mein-einmaliger-code-4711"
    try:
        assert client.get("/einrichtung").status_code == 403
    finally:
        app.config["EINRICHTUNGS_CODE"] = ""
    app.config["EINRICHTUNGS_CODE"] = "zu-kurz"
    try:
        # Ein kurzer Code zählt nicht: von innen frei, von außen gesperrt
        assert client.get("/einrichtung").status_code == 200
        aussen = client.get(
            "/einrichtung",
            environ_base={"REMOTE_ADDR": "203.0.113.50"},
            base_url="https://steuy.example",
        )
        assert aussen.status_code == 403 and "mindestens 16 Zeichen" in aussen.get_data(
            as_text=True
        )
    finally:
        app.config["EINRICHTUNGS_CODE"] = ""
    app.config["BASIS_URL"] = "https://steuy.example"
    try:
        assert client.get("/einrichtung").status_code == 403
    finally:
        app.config["BASIS_URL"] = ""


# ---------- Runde 2: Dateien ----------


def test_rechnungsnummer_suche_bleibt_bei_langen_leerzeichenfolgen_schnell():
    from app.domain.belegerkennung import aus_text, finde_nummer

    start = time.monotonic()
    assert finde_nummer("Rechnungsnr" + " " * 200_000 + "!") is None
    assert aus_text("Rechnungsnr" + " " * 190_000 + "!").belegnummer is None
    assert time.monotonic() - start < 2
    assert finde_nummer("Rechnungsnr.: RE-2026-0042") == "RE-2026-0042"
    assert finde_nummer("Rechnung Nr 4711") == "4711"
    assert finde_nummer("Invoice # A-17") == "A-17"


def test_riesige_xml_wird_nicht_eingelesen():
    from app.domain.erechnung import MAX_XML, ERechnungFehler, aus_xml

    with pytest.raises(ERechnungFehler, match="zu groß"):
        aus_xml(b"<a>" + b"<b/>" * (MAX_XML // 4 + 10) + b"</a>")


def test_null_zeichen_im_belegtext_bricht_den_upload_nicht_ab(angemeldet, session, monkeypatch):
    from app.domain.belegerkennung import Vorschlag
    from app.models import Beleg
    from app.services import belege
    from tests.test_belege import text_pdf

    monkeypatch.setattr(
        belege,
        "lies_aus",
        lambda mime, inhalt: (
            "Summe\x00 12,50",
            Vorschlag(quelle="text", lieferant="Muster\x00 GmbH"),
        ),
    )
    antwort = angemeldet.post(
        "/belege/hochladen",
        data={"dateien": (io.BytesIO(text_pdf("Beleg mit Null")), "null.pdf")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert antwort.status_code == 200
    beleg = session.execute(select(Beleg)).scalar_one()
    assert beleg.text == "Summe 12,50" and beleg.vorschlag["lieferant"] == "Muster GmbH"


def test_progressives_riesenbild_wird_nicht_entpackt(app, monkeypatch):
    """Progressive JPEGs brauchen den vollen Speicher, auch wenn sie verkleinert geladen werden."""
    from PIL import Image

    from app.services import texterkennung

    monkeypatch.setattr(texterkennung, "verfuegbar", lambda: True)
    monkeypatch.setattr(texterkennung, "MAX_SPEICHER", 2_000_000)
    monkeypatch.setattr(
        texterkennung, "_ocr", lambda bild: pytest.fail("zu großes Bild wurde verarbeitet")
    )
    puffer = io.BytesIO()
    Image.new("RGB", (1200, 1200), "white").save(puffer, format="JPEG", progressive=True)
    with app.app_context():
        assert texterkennung.erkenne("image/jpeg", puffer.getvalue()) is None


def test_normales_handyfoto_wird_weiter_erkannt(app, monkeypatch):
    from PIL import Image

    from app.services import texterkennung

    gesehen = []
    monkeypatch.setattr(texterkennung, "verfuegbar", lambda: True)
    monkeypatch.setattr(texterkennung, "_ocr", lambda bild: gesehen.append(bild.size) or "Text")
    puffer = io.BytesIO()
    Image.new("RGB", (4000, 3000), "white").save(puffer, format="JPEG")  # 12 Megapixel
    with app.app_context():
        assert texterkennung.erkenne("image/jpeg", puffer.getvalue()) == "Text"
    assert gesehen


def test_zip_mit_sehr_vielen_eintraegen_wird_vor_dem_oeffnen_abgelehnt():
    import zipfile

    from app.domain.datev_archiv import zu_viele_dateien

    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w") as z:
        for i in range(50):
            z.writestr(f"d{i}.txt", "")
    daten = puffer.getvalue()
    assert zu_viele_dateien(daten, 10) and not zu_viele_dateien(daten, 100)
    assert not zu_viele_dateien(b"kein zip")
    # Zählerfeld auf „steht woanders“ (ZIP64): wird abgelehnt statt geöffnet
    ende = daten.rfind(b"PK\x05\x06")
    manipuliert = daten[: ende + 10] + b"\xff\xff" + daten[ende + 12 :]
    assert zu_viele_dateien(manipuliert, 100000)


def test_shop_adresse_leeren_loescht_die_schluessel(angemeldet, shop_verbunden, session, app):
    """Sonst ließe sich die Regel in zwei Schritten umgehen: erst Adresse leeren, dann eine neue."""
    leer = {"shop_schluessel": "", "shop_geheimnis": ""}
    assert angemeldet.post("/einstellungen/shop", data={"shop_url": "", **leer}).status_code == 302
    session.refresh(shop_verbunden)
    assert shop_verbunden.shop_schluessel is None and shop_verbunden.shop_geheimnis is None
    assert (
        angemeldet.post(
            "/einstellungen/shop", data={"shop_url": "https://boese.example", **leer}
        ).status_code
        == 302
    )
    with app.app_context():
        from app.services import shop

        assert not shop.eingerichtet()


def test_nat64_gilt_als_internes_ziel(app, monkeypatch):
    from app.services import shop

    monkeypatch.setattr(
        shop.socket,
        "getaddrinfo",
        lambda host, port: [(None, None, None, "", ("64:ff9b::c0a8:101", 0))],
    )
    with app.app_context(), pytest.raises(shop.ShopFehler, match="eigene Netz"):
        shop.pruefe_ziel("shop.example.de")


def test_datev_belegfeld_behaelt_fuehrendes_minus():
    from app.domain.datev import _text

    assert _text("-2026-001", 36, formelzeichen="=@") == '"-2026-001"'
    assert _text("=1+1", 36, formelzeichen="=@") == '"1+1"'


def test_dateiname_ersetzt_verbotene_zeichen_statt_sie_zu_loeschen():
    from app.web.download import sauberer_name

    assert sauberer_name("Rechnung-2026/0042.pdf") == "Rechnung-2026-0042.pdf"
    assert sauberer_name("Rechnung\u00a0Nr 7.pdf") == "Rechnung-Nr-7.pdf"
    assert (
        sauberer_name("Angebot Gartenpflege März-AN-0007.pdf")
        == "Angebot-Gartenpflege-März-AN-0007.pdf"
    )
