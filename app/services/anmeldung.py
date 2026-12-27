import hashlib
import hmac
import ipaddress
from datetime import UTC, datetime, timedelta

from flask import current_app
from sqlalchemy import delete, func, select

from app.domain.passwort import normalisiere_email, pruefe_passwort
from app.domain.sperre import FENSTER, MAX_JE_KONTO, MAX_JE_KONTO_UND_ADRESSE, gesperrt
from app.extensions import db
from app.models import Anmeldeversuch, Nutzer
from app.services.protokoll import protokolliere


class ZuVieleVersuche(RuntimeError):
    pass


def _hash(wert: str, bereich: str = "") -> str:
    """Prüfsumme für die Zählertabelle. Jeder Zähler hat seinen eigenen Bereich, getrennt durch
    ein Zeichen, das in keiner Eingabe vorkommen kann. Sonst ließe sich über das E-Mail-Feld
    der Anmeldung („zweiter-faktor:opfer@…“) ein fremder Zähler füllen."""
    schluessel = current_app.config["SECRET_KEY"].encode()
    text = f"{bereich}\x00{wert}".encode("utf-8", "surrogatepass")
    return hmac.new(schluessel, text, hashlib.sha256).hexdigest()


# Zählerbereiche (erste Spalte der Tabelle, „email_hash“)
B_ANMELDUNG = "anmeldung"
B_ZWEITER_FAKTOR = "zweiter-faktor"
B_ZWEITER_FAKTOR_GERAET = "zweiter-faktor-geraet"
B_GERAETE = "anmeldung-geraete"
B_BESTAETIGUNG = "bestaetigung"


def adresse_normal(ip: str | None) -> str:
    """Adresse, wie sie für Sperren zählt. Bei IPv6 das /64-Netz: Ein einzelner Anschluss hat
    dort Milliarden Adressen, mit der vollen Adresse griffe keine Sperre je Absender."""
    try:
        adresse = ipaddress.ip_address((ip or "").split("%")[0])
    except ValueError:
        return ip or "unbekannt"
    if isinstance(adresse, ipaddress.IPv6Address):
        if adresse.ipv4_mapped:
            return str(adresse.ipv4_mapped)
        return str(ipaddress.ip_network(f"{adresse}/64", strict=False).network_address) + "/64"
    return str(adresse)


def absender_hash(ip: str | None, geraet: str | None = None, bereich: str = "") -> str:
    """Wer fragt: ein bekanntes Gerät (siehe app/web/geraet.py) oder sonst die Adresse.
    Der Bereich trennt die Zähler von Anmeldung und Kundenportal."""
    if geraet:
        return _hash(geraet, "absender-geraet")
    return _hash(adresse_normal(ip), f"absender-{bereich or 'anmeldung'}")


def _fehlversuche(
    jetzt: datetime, fenster: timedelta = FENSTER, seit_erfolg: bool = True, **gleich: str
) -> list[datetime]:
    """Fehlversuche, deren Spalten (email_hash, ip_hash) den Werten entsprechen. In der Regel
    nur die seit dem letzten Erfolg."""
    bedingung = [getattr(Anmeldeversuch, spalte) == wert for spalte, wert in gleich.items()]
    abfrage = select(Anmeldeversuch.zeitpunkt).where(
        *bedingung,
        Anmeldeversuch.erfolgreich.is_(False),
        Anmeldeversuch.zeitpunkt >= jetzt - fenster,
    )
    if seit_erfolg:
        letzter_erfolg = db.session.execute(
            select(func.max(Anmeldeversuch.zeitpunkt)).where(*bedingung, Anmeldeversuch.erfolgreich)
        ).scalar()
        if letzter_erfolg:
            abfrage = abfrage.where(Anmeldeversuch.zeitpunkt > letzter_erfolg)
    return list(db.session.execute(abfrage).scalars())


def _merke(email_hash: str, ip_hash: str, erfolgreich: bool, jetzt: datetime) -> None:
    db.session.execute(
        delete(Anmeldeversuch).where(Anmeldeversuch.zeitpunkt < jetzt - timedelta(days=1))
    )
    db.session.add(
        Anmeldeversuch(
            zeitpunkt=jetzt, email_hash=email_hash, ip_hash=ip_hash, erfolgreich=erfolgreich
        )
    )


def _protokolliere_fehlversuch(
    aktion: str, nutzer: Nutzer | None, email_hash: str, absender: str, jetzt: datetime
) -> None:
    """Fehlversuche stehen im unlöschbaren Protokoll nur, wenn sie etwas sagen: der erste in
    einem Zeitfenster und der, mit dem eine Sperre beginnt. Für unbekannte Konten gar nicht.
    Sonst könnte jeder das Protokoll von außen unbegrenzt füllen."""
    # Die Abfragen laufen auch für unbekannte Konten, damit die Antwortzeit nicht verrät, ob
    # es das Konto gibt.
    je_absender = len(_fehlversuche(jetzt, email_hash=email_hash, ip_hash=absender))
    je_konto = len(_fehlversuche(jetzt, email_hash=email_hash))
    gesperrt_jetzt = je_absender == MAX_JE_KONTO_UND_ADRESSE or je_konto == MAX_JE_KONTO
    if nutzer is not None and (je_konto == 1 or gesperrt_jetzt):
        protokolliere(
            aktion,
            nutzer_id=nutzer.id,
            details={"fehlversuche": je_konto, "gesperrt": gesperrt_jetzt},
        )


def pruefe_anmeldung(
    email: str, passwort: str, ip: str = "unbekannt", geraet: str | None = None
) -> Nutzer | None:
    """Gibt den Nutzer zurück, wenn E-Mail und Passwort stimmen und das Konto aktiv ist.

    Nach zu vielen Fehlversuchen (siehe app/domain/sperre.py) wird für 15 Minuten gesperrt
    (ZuVieleVersuche), ohne zu verraten, ob es das Konto gibt. „geraet“ ist die Kennung eines
    Geräts, von dem sich dieses Konto schon einmal angemeldet hat: Es hat einen eigenen Zähler
    und bleibt nutzbar, auch wenn Fremde das Konto von überall her mit Fehlversuchen belegen.
    """
    jetzt = datetime.now(UTC)
    adresse = sauber(email)
    email_hash = _hash(adresse, B_ANMELDUNG)
    absender = absender_hash(ip, geraet)
    _pruefe_sperre(email_hash, absender, jetzt, bekannt=bool(geraet))
    _pruefe_geraete(adresse, geraet, jetzt)

    nutzer = db.session.execute(select(Nutzer).where(Nutzer.email == adresse)).scalar_one_or_none()

    passt = pruefe_passwort(nutzer.passwort_hash if nutzer else None, passwort)
    if nutzer and passt and nutzer.is_active:
        if nutzer.totp_aktiv:
            # Erst nach dem zweiten Faktor zählt die Anmeldung als erfolgreich. Sonst könnte
            # jemand mit dem Passwort den Fehlerzähler zurücksetzen und Codes durchprobieren.
            protokolliere("anmeldung_passwort_ok", nutzer_id=nutzer.id)
        else:
            _merke(email_hash, absender, True, jetzt)
            protokolliere("anmeldung", nutzer_id=nutzer.id)
        db.session.commit()
        return nutzer

    _merke(email_hash, absender, False, jetzt)
    if geraet:
        _merke(_hash(adresse, B_GERAETE), absender, False, jetzt)
    _protokolliere_fehlversuch("anmeldung_fehlgeschlagen", nutzer, email_hash, absender, jetzt)
    db.session.commit()
    return None


def sauber(email: str | None) -> str:
    """E-Mail für die Suche nach dem Konto: einheitlich geschrieben, ohne Steuerzeichen (ein
    Null-Zeichen lehnt die Datenbank mit einem Fehler ab), höchstens so lang wie eine Adresse."""
    text = "".join(z for z in (email or "") if z.isprintable())
    return normalisiere_email(text)[:254]


# Bekannte Geräte sind von der Grenze je Konto ausgenommen, jedes hat fünf Versuche. Damit
# viele Geräte-Cookies zusammen kein Freibrief sind, gilt für alle bekannten Geräte eines
# Kontos gemeinsam diese Grenze.
MAX_GERAETE_JE_KONTO = 30


def _pruefe_geraete(adresse: str, geraet: str | None, jetzt: datetime) -> None:
    if geraet and len(_fehlversuche(jetzt, email_hash=_hash(adresse, B_GERAETE))) >= (
        MAX_GERAETE_JE_KONTO
    ):
        raise ZuVieleVersuche("Zu viele Anmeldeversuche. Bitte in 15 Minuten erneut versuchen.")


def _pruefe_sperre(email_hash: str, absender: str, jetzt: datetime, bekannt: bool = False) -> None:
    if gesperrt(
        _fehlversuche(jetzt, email_hash=email_hash, ip_hash=absender),
        # Je Absender ohne Rücksetzen: Ein eigener Erfolg (anderes Konto, eigener Kundenlink)
        # darf das Durchprobieren vieler Konten nicht wieder freigeben.
        _fehlversuche(jetzt, seit_erfolg=False, ip_hash=absender),
        jetzt,
        # Die Grenze je Konto über alle Absender gilt nicht für bekannte Geräte: Sonst könnte
        # jeder, der die E-Mail-Adresse kennt, den Inhaber dauerhaft aussperren.
        None if bekannt else _fehlversuche(jetzt, email_hash=email_hash),
    ):
        raise ZuVieleVersuche("Zu viele Anmeldeversuche. Bitte in 15 Minuten erneut versuchen.")


# Zweiter Faktor: Ein sechsstelliger Code hat nur eine Million Möglichkeiten. Zusätzlich zur
# Sperre oben gilt deshalb je Konto eine enge Grenze über eine ganze Stunde.
ZWEITER_FAKTOR_FENSTER = timedelta(hours=1)
ZWEITER_FAKTOR_MAX = 10
ZWEITER_FAKTOR_MAX_GERAETE = 20


def pruefe_zweiten_faktor(
    nutzer: Nutzer, code: str, ip: str = "unbekannt", geraet: str | None = None
) -> bool:
    """Zweiter Schritt der Anmeldung. Fehlversuche zählen zur selben Sperre wie Passwörter."""
    from app.services.zwei_faktor import pruefe_code_fuer

    jetzt = datetime.now(UTC)
    email_hash = _hash(nutzer.email, B_ANMELDUNG)
    # Bekannte Geräte zählen eigens: So kann, wer das Passwort kennt, den Inhaber nicht vom
    # zweiten Schritt aussperren, und auch viele Geräte zusammen haben eine feste Grenze.
    bereich = B_ZWEITER_FAKTOR_GERAET if geraet else B_ZWEITER_FAKTOR
    grenze = ZWEITER_FAKTOR_MAX_GERAETE if geraet else ZWEITER_FAKTOR_MAX
    code_hash = _hash(nutzer.email, bereich)
    absender = absender_hash(ip, geraet)
    _pruefe_sperre(email_hash, absender, jetzt, bekannt=bool(geraet))
    _pruefe_geraete(nutzer.email, geraet, jetzt)
    falsche = _fehlversuche(jetzt, fenster=ZWEITER_FAKTOR_FENSTER, email_hash=code_hash)
    if len(falsche) >= grenze:
        raise ZuVieleVersuche("Zu viele falsche Codes. Bitte in einer Stunde erneut versuchen.")
    if pruefe_code_fuer(nutzer, code):
        _merke(email_hash, absender, True, jetzt)
        _merke(code_hash, absender, True, jetzt)
        protokolliere("anmeldung", nutzer_id=nutzer.id, details={"zwei_faktor": True})
        db.session.commit()
        return True
    _merke(email_hash, absender, False, jetzt)
    _merke(code_hash, absender, False, jetzt)
    if geraet:
        _merke(_hash(nutzer.email, B_GERAETE), absender, False, jetzt)
    _protokolliere_fehlversuch("zweiter_faktor_falsch", nutzer, email_hash, absender, jetzt)
    gesperrt_jetzt = len(falsche) + 1 == grenze
    if gesperrt_jetzt:
        protokolliere(
            "zweiter_faktor_gesperrt",
            nutzer_id=nutzer.id,
            details={"fehlversuche": len(falsche) + 1},
        )
    db.session.commit()
    if gesperrt_jetzt:
        _warne_vor_bekanntem_passwort(nutzer)
    return False


def _warne_vor_bekanntem_passwort(nutzer: Nutzer) -> None:
    """Viele falsche Codes heißen: Jemand hat das richtige Passwort, aber nicht den zweiten
    Faktor. Das sollte der Inhaber erfahren."""
    from app.services.mail import MailFehler, eingerichtet, sende

    if not eingerichtet():
        return
    text = (
        f"Hallo {nutzer.name},\n\n"
        "bei der Anmeldung an deinem steuy-Konto wurde das richtige Passwort eingegeben, danach "
        "aber mehrfach ein falscher Code. Der zweite Schritt ist deshalb für eine Stunde "
        "gesperrt.\n\n"
        "Warst du das nicht, kennt jemand dein Passwort. Ändere es bitte gleich unter Profil. "
        "Das meldet auch alle Geräte ab.\n"
    )
    try:
        sende(an=nutzer.email, betreff="steuy: mehrere falsche Anmeldecodes", text=text)
    except MailFehler:
        current_app.logger.warning("Warnung an %s nicht versendet", nutzer.id)


def pruefe_eigenes_passwort(nutzer: Nutzer, passwort: str, ip: str = "unbekannt") -> bool:
    """Passwortabfrage für Angemeldete vor heiklen Änderungen (Passkey, Zwei-Faktor). Zählt
    zur selben Sperre: Wer nur eine offene Sitzung hat, kann das Passwort nicht durchprobieren."""
    jetzt = datetime.now(UTC)
    email_hash = _hash(nutzer.email, B_BESTAETIGUNG)
    absender = absender_hash(ip, bereich="bestaetigung")
    if len(_fehlversuche(jetzt, email_hash=email_hash)) >= MAX_JE_KONTO_UND_ADRESSE:
        raise ZuVieleVersuche("Zu viele falsche Passwörter. Bitte in 15 Minuten erneut versuchen.")
    richtig = pruefe_passwort(nutzer.passwort_hash, passwort or "")
    _merke(email_hash, absender, richtig, jetzt)
    if not richtig:
        protokolliere("passwortabfrage_falsch", nutzer_id=nutzer.id)
    db.session.commit()
    return richtig


def protokolliere_abmeldung(nutzer_id: int) -> None:
    protokolliere("abmeldung", nutzer_id=nutzer_id)
    db.session.commit()
