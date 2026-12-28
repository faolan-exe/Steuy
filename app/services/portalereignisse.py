"""Was Kunden im getrennten Kundenportal getan haben: abholen, prüfen, übernehmen.

Alles, was von dort kommt, ist eine Eingabe von außen. Das Portal steht im Internet und kann
übernommen sein. Wer es übernimmt, soll in steuy nicht mehr erreichen als das, was ein Kunde im
Portal auch darf, und auch das nur in Grenzen:

- Jedes Ereignis wird auf Typ und Länge geprüft und bezieht sich nur auf Belege, die über genau
  diesen Link oder dieses Konto erreichbar sind.
- Für jede Art gibt es Obergrenzen je Kunde, je Beleg und insgesamt (GRENZEN). Was darüber
  liegt, fällt weg, ohne Mail und ohne Zeile im Protokoll.
- Ein Kundenkonto entsteht nur, wenn der Kunde einen Code eingibt, den steuy selbst erzeugt und
  an seine hinterlegte Adresse geschickt hat. Das Portal kennt diesen Code nie.
"""

import base64
import hmac
import io
import ipaddress
import re
import secrets
from datetime import UTC, date, datetime, timedelta

from flask import current_app
from sqlalchemy import delete, func, select, update

from app.extensions import db
from app.models import (
    Anmeldeversuch,
    Gewerbe,
    Kontakt,
    Kundenanfrage,
    Kundenlink,
    PortalCode,
    PortalStand,
    Rechnung,
    Zahlungsmeldung,
)
from app.services import benachrichtigungen, kundenportal
from app.services.einrichtung import aktuelles_gewerbe
from app.services.portalverbindung import PortalFehler, frist, ruf
from app.services.protokoll import protokolliere

MAX_ID = 2**53
MAX_JE_ABRUF = 200
MAX_UNTERSCHRIFT = 200 * 1024
CODE = re.compile(r"[0-9]{8}")
VORGANG = re.compile(r"[A-Za-z0-9_-]{16,64}")
STEUERZEICHEN = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]")
CODE_GUELTIG = timedelta(minutes=10)
MAX_CODEVERSUCHE = 5
# So oft darf das Portal von selbst „neu aufgesetzt“ oder „Stand zurückgespielt“ melden
WECHSEL_ABSTAND = timedelta(hours=6)

# Obergrenzen: Name → (je Stunde, je Tag). Mit Kennung gelten sie je Kunde bzw. je Beleg, ohne
# Kennung für die ganze Installation.
GRENZEN = {
    "code": (5, 20),  # Anmeldecodes je Kunde (neue Geräte)
    "code-gesamt": (60, 300),
    # Codes für neue Konten haben ihren eigenen Topf: Wer die Anmeldecodes aufbraucht, hält
    # damit niemanden vom Anlegen eines Kontos ab, und umgekehrt.
    "kontocode": (5, 20),
    "kontocode-gesamt": (30, 100),
    # Codes für Browser, die beim Kunden schon angemeldet waren, zählen getrennt: Wer nur die
    # E-Mail-Adressen kennt und die Grenzen oben aufbraucht, sperrt diese Kunden nicht aus.
    "code-bekannt": (5, 20),
    "code-bekannt-gesamt": (60, 200),
    "kontoversuch": (10, 20),  # Eingaben des Konto-Codes je Kunde
    "kontoversuch-gesamt": (100, 300),
    "kontoende": (2, 4),  # „Konto gelöscht“ je Kunde
    "anfrage": (5, 5),  # je Kunde
    "anfrage-gesamt": (30, 60),
    "zahlung": (3, 3),  # Zahlungsmeldungen je Rechnung
    "zahlung-gesamt": (60, 150),
    "entscheidung": (5, 5),  # Versuche je Angebot, auch die abgelehnten
    "entscheidung-gesamt": (60, 150),
    "sperre-gesamt": (10, 20),  # Links, die das Portal als gesperrt meldet
    "mail-inhaber": (20, 40),
    "verworfen": (30, 60),  # Protokollzeilen über abgelehnte Ereignisse
    "flut": (1000, 3000),  # abgelehnte oder überzählige Ereignisse, dann hält steuy das Portal an
}


ART = re.compile(r"[a-z_]{1,30}")
INSTANZ = re.compile(r"[0-9a-f]{8,64}")


class Uebergangen(Exception):
    """Ein Ereignis über der Obergrenze: fällt weg, ohne Spur im Protokoll. Mit `flut` zählt
    es zu den auffälligen Meldungen, bei denen steuy irgendwann die Verbindung anhält. Das
    gilt nicht für die Bitte um einen Code: Die kann jeder Besucher des Portals auslösen."""

    def __init__(self, name: str, flut: bool = True) -> None:
        super().__init__(name)
        self.flut = flut


# ---------- Obergrenzen ----------


def _zaehler(name: str, kennung: str) -> str:
    from app.services.anmeldung import _hash

    return _hash(kennung, f"portal-{name}")


def _anzahl(schluessel: str, fenster: timedelta) -> int:
    return db.session.scalar(
        select(func.count())
        .select_from(Anmeldeversuch)
        .where(
            Anmeldeversuch.email_hash == schluessel,
            Anmeldeversuch.zeitpunkt >= datetime.now(UTC) - fenster,
        )
    )


def im_rahmen(name: str, kennung: str = "") -> bool:
    """Zählt einen Vorgang und sagt, ob er noch unter der Obergrenze liegt. Gezählt wird sofort
    und dauerhaft, auch wenn der Vorgang danach scheitert: Auch Fehlversuche kosten."""
    from app.services.anmeldung import _hash, _merke

    je_stunde, je_tag = GRENZEN[name]
    schluessel = _zaehler(name, kennung)
    if (
        _anzahl(schluessel, timedelta(hours=1)) >= je_stunde
        or _anzahl(schluessel, timedelta(hours=24)) >= je_tag
    ):
        return False
    _merke(schluessel, _hash("portal", "portal-absender"), False, datetime.now(UTC))
    db.session.commit()
    return True


def _verlange(*grenzen: tuple[str, str], flut: bool = True) -> None:
    for name, kennung in grenzen:
        if not im_rahmen(name, kennung):
            raise Uebergangen(name, flut)


# ---------- Abholen ----------


def _nummer(wert, hoechstens: int = MAX_ID) -> int | None:
    """Eine Nummer von außen: echte ganze Zahl (kein Wahrheitswert), größer null, im Rahmen."""
    return wert if type(wert) is int and 0 < wert < hoechstens else None


def hole_ereignisse(warten: int = 0, ergebnis=None):
    """Holt, was Kunden getan haben, und verarbeitet jedes Ereignis einzeln. Ein kaputtes
    Ereignis hält die anderen nicht auf."""
    from app.services.portalabgleich import Ergebnis, allein

    ergebnis = ergebnis or Ergebnis()
    gewerbe = aktuelles_gewerbe()
    nach = gewerbe.portal_ereignis_nr or 0
    ziel = (gewerbe.portal_adresse, gewerbe.portal_schluessel)
    antwort = ruf(
        "GET",
        f"/sync/v1/ereignisse?nach={nach}&warten={int(warten)}",
        zeitlimit=warten + 20,
        ohne_transaktion=True,
    )
    with allein(5) as frei:
        if not frei:
            return ergebnis  # ein anderer Abgleich verarbeitet gerade: beim nächsten Mal
        gewerbe = aktuelles_gewerbe()
        db.session.refresh(gewerbe)
        if (gewerbe.portal_adresse, gewerbe.portal_schluessel) != ziel or not gewerbe.portal_aktiv:
            # Während des Wartens wurde ein anderes Portal eingetragen oder ausgeschaltet:
            # Diese Antwort gehört zum alten
            return ergebnis
        _verarbeite_antwort(antwort, ergebnis)
    return ergebnis


def _verarbeite_antwort(antwort: dict, ergebnis) -> None:
    gewerbe = aktuelles_gewerbe()
    letzte = gewerbe.portal_ereignis_nr or 0
    instanz = antwort.get("instanz")
    if (
        type(instanz) is str
        and INSTANZ.fullmatch(instanz)
        and _instanz_gewechselt(gewerbe, instanz)
    ):
        return  # neu aufgesetztes Portal: beim nächsten Lauf alles neu übertragen
    hoechste = antwort.get("letzte")
    if type(hoechste) is int and 0 <= hoechste < letzte:
        # Im Portal wurde ein älterer Stand zurückgespielt: Seine Nummern beginnen tiefer als
        # unser Merker. Von vorn lesen, sonst gingen die nächsten Ereignisse verloren.
        from app.services.portalabgleich import merke_leeren

        _nur_selten("einen zurückgespielten Stand")
        gewerbe.portal_ereignis_nr = 0
        merke_leeren()  # was dort wieder aufgetaucht ist, kennt steuy nicht: leeren, neu füllen
        protokolliere("kundenportal_ereignisse_von_vorn", details={"portal": hoechste})
        db.session.commit()
        return
    liste = antwort.get("ereignisse")
    if not isinstance(liste, list):
        return
    verarbeitet = False
    for eintrag in liste[:MAX_JE_ABRUF]:
        nr = _nummer(eintrag.get("nr")) if isinstance(eintrag, dict) else None
        if nr is None or nr <= letzte:
            continue
        # Der Merker steigt in derselben Transaktion wie die Wirkung des Ereignisses
        aktuelles_gewerbe().portal_ereignis_nr = nr
        try:
            verarbeite(eintrag)
            db.session.commit()
        except Uebergangen as grenze:
            db.session.rollback()
            _merke_nummer(nr)
            if grenze.flut:
                _zaehle_flut()
        except Exception as fehler:  # noqa: BLE001 - Eingabe von außen stoppt den Lauf nie
            db.session.rollback()
            _merke_nummer(nr)
            _verwirf(eintrag, nr, fehler)
        letzte, verarbeitet = nr, True
        ergebnis.ereignisse += 1
        if not aktuelles_gewerbe().portal_aktiv:
            break  # angehalten (Flut): nichts weiter verarbeiten
    if verarbeitet:
        # Klappt das Quittieren nicht, bleiben die Ereignisse im Portal liegen. steuy
        # verarbeitet sie trotzdem kein zweites Mal: Der Merker steht schon dahinter.
        try:
            ruf("POST", "/sync/v1/ereignisse/erledigt", {"bis": letzte})
        except PortalFehler:
            current_app.logger.warning("Ereignisse im Kundenportal nicht quittiert")


def _verwirf(eintrag: dict, nr: int, fehler: Exception) -> None:
    """Ein Ereignis, das steuy nicht übernimmt. Auch hierbei darf nichts den Lauf stoppen."""
    try:
        art = eintrag.get("art")
        # Nur bekannte Schreibweisen kommen ins Protokoll, nie freier Text aus dem Portal
        art = art if type(art) is str and ART.fullmatch(art) else "?"
        current_app.logger.warning(
            "Ereignis %s (%s) aus dem Kundenportal verworfen: %s", nr, art, type(fehler).__name__
        )
        if im_rahmen("verworfen"):
            protokolliere("kundenportal_ereignis_verworfen", details={"nr": nr, "art": art})
            db.session.commit()
        _zaehle_flut()
        _loesche_vermerk(eintrag)
    except Exception:  # noqa: BLE001
        db.session.rollback()
        current_app.logger.warning("Ereignis %s: Verwerfen nicht sauber abgeschlossen", nr)


def _merke_nummer(nr: int) -> None:
    aktuelles_gewerbe().portal_ereignis_nr = nr
    db.session.commit()


def _zaehle_flut() -> None:
    """Sehr viele ungültige oder überzählige Ereignisse: Das Portal ist kaputt oder in fremder
    Hand. steuy hält den Abgleich an und sagt Bescheid."""
    if im_rahmen("flut"):
        return
    gewerbe = aktuelles_gewerbe()
    if not gewerbe.portal_aktiv:
        return
    gewerbe.portal_aktiv = False
    gewerbe.portal_fehler = (
        "Angehalten: Das Kundenportal hat ungewöhnlich viele ungültige Meldungen geschickt. "
        "Bitte das Portal prüfen und danach wieder einschalten."
    )
    protokolliere("kundenportal_angehalten", details={"grund": "flut"})
    benachrichtigungen.melde(
        "portal_angehalten", "Kundenportal angehalten: ungewöhnlich viele ungültige Meldungen"
    )
    db.session.commit()
    _melde_inhaber(
        "Kundenportal angehalten",
        "steuy hat die Verbindung zum Kundenportal angehalten: Von dort kamen ungewöhnlich "
        "viele ungültige Meldungen. Das spricht für einen Fehler im Portal oder dafür, dass "
        "jemand Fremdes Zugriff darauf hat.\n\nIn deiner Buchhaltung ist nichts verändert. "
        "Bitte prüfe das Portal (oder setze es neu auf) und schalte es danach in steuy unter "
        "Einstellungen → Kundenportal wieder ein.\n",
        immer=True,
    )


def _nur_selten(was: str) -> None:
    """Das Portal darf steuy nicht in eine Schleife schicken, in der immer wieder alles neu
    übertragen wird: Ob neue Installation oder zurückgespielter Stand, von selbst folgt steuy
    dem höchstens einmal in sechs Stunden."""
    eintrag = db.session.get(PortalStand, ("wechsel", "1"))
    jetzt = datetime.now(UTC)
    if eintrag is not None and jetzt - eintrag.uebertragen_am < WECHSEL_ABSTAND:
        raise PortalFehler(
            f"Das Kundenportal meldet schon wieder {was}. Das kommt höchstens alle sechs "
            "Stunden von selbst zum Zug. Sofort geht es mit „Alles neu übertragen“ unter "
            "Einstellungen → Kundenportal."
        )
    if eintrag is None:
        eintrag = PortalStand(art="wechsel", kennung="1", pruefsumme="-")
        db.session.add(eintrag)
    eintrag.uebertragen_am = jetzt
    db.session.commit()


def _instanz_gewechselt(gewerbe: Gewerbe, instanz: str) -> bool:
    """Das Portal nennt eine Kennung, die sich bei einer Neuinstallation ändert. Dann ist dort
    nichts mehr von uns: Stand als veraltet merken, damit alles neu übertragen wird."""
    import hashlib

    from app.services.portalabgleich import merke_leeren, vergiss_stand

    eintrag = db.session.get(PortalStand, ("instanz", "1"))
    kennung = hashlib.sha256(instanz.encode("utf-8", "replace")).hexdigest()
    if eintrag is not None and eintrag.pruefsumme == kennung:
        return False
    if eintrag is None:
        db.session.add(PortalStand(art="instanz", kennung="1", pruefsumme=kennung))
        db.session.commit()
        return False
    _nur_selten("eine neue Installation")
    vergiss_stand(gewerbe, ereignisse=True)
    # Sicher ist sicher: Auch ein angeblich neues Portal wird vor dem Füllen geleert
    merke_leeren()
    eintrag.pruefsumme = kennung
    protokolliere("kundenportal_neu_aufgesetzt")
    db.session.commit()
    return True


def _loesche_vermerk(eintrag: dict) -> None:
    """steuy übernimmt eine Annahme oder Zahlungsmeldung nicht. Im Portal stünde sonst für
    immer „Angenommen“ oder „Zahlung gemeldet“, und der Kunde könnte nichts mehr tun."""
    daten = eintrag.get("daten")
    if eintrag.get("art") not in ("angebot_entschieden", "zahlung_gemeldet"):
        return
    beleg_id = _nummer(daten.get("beleg_id")) if isinstance(daten, dict) else None
    if beleg_id is None:
        return
    try:
        with frist(10):
            ruf("DELETE", f"/sync/v1/belege/{beleg_id}/vermerke")
    except PortalFehler:
        current_app.logger.warning("Vermerk zu Beleg %s im Portal nicht gelöscht", beleg_id)


# ---------- Prüfen ----------


def _text(daten: dict, feld: str, laenge: int) -> str:
    """Einzeiliger Text von außen: ohne Steuerzeichen und ohne Zeichen, die die Schreibrichtung
    drehen (damit ließe sich in Mail und Protokoll etwas anderes vortäuschen)."""
    wert = daten.get(feld)
    if type(wert) is not str:
        return ""
    return " ".join(STEUERZEICHEN.sub("", wert[: laenge * 4]).split())[:laenge]


def _mehrzeilig(daten: dict, feld: str, laenge: int) -> str:
    wert = daten.get(feld)
    if type(wert) is not str:
        return ""
    wert = wert[: laenge * 4].replace("\r\n", "\n").replace("\r", "\n")
    wert = STEUERZEICHEN.sub("", wert)
    return "".join(z for z in wert if z.isprintable() or z == "\n").strip()[:laenge]


def _zeit(wert, fruehestens: datetime | None = None) -> datetime:
    """Zeitpunkt aus dem Portal. Nie in der Zukunft und nie vor dem, was hier feststeht: Die Uhr
    des Portals ist nicht maßgeblich."""
    jetzt = datetime.now(UTC)
    try:
        zeit = datetime.fromisoformat(wert) if type(wert) is str else jetzt
    except ValueError:
        zeit = jetzt
    if zeit.tzinfo is None:
        zeit = zeit.replace(tzinfo=UTC)
    zeit = min(zeit, jetzt)
    return max(zeit, fruehestens) if fruehestens else zeit


def _adresse(daten: dict) -> str | None:
    wert = daten.get("adresse")
    try:
        return str(ipaddress.ip_address(wert)) if type(wert) is str else None
    except ValueError:
        return None


def _hat_konto(kontakt: Kontakt | None) -> bool:
    from app.services.portalabgleich import hat_konto

    return kontakt is not None and hat_konto(kontakt, aktuelles_gewerbe())


def _rechnung_aus(daten: dict) -> tuple[Rechnung, Kundenlink | None]:
    """Der Beleg, auf den sich ein Ereignis bezieht, und der Link, über den es kam. Geprüft
    wird, dass Link bzw. Kundenkonto wirklich zu diesem Beleg gehören."""
    beleg_id = _nummer(daten.get("beleg_id"))
    rechnung = db.session.get(Rechnung, beleg_id) if beleg_id else None
    if rechnung is None or rechnung.ist_entwurf:
        raise ValueError("unbekannter Beleg")
    if rechnung.belegart not in kundenportal.PORTAL_BELEGARTEN:
        raise ValueError("Beleg nicht fürs Portal")
    kennung = daten.get("link")
    if type(kennung) is str and kennung.isascii() and kennung.isdigit() and len(kennung) <= 15:
        link = db.session.get(Kundenlink, int(kennung))
        if link is None or link.rechnung_id != rechnung.id or not link.aktiv:
            raise ValueError("Link passt nicht zum Beleg")
        return rechnung, link
    konto = _nummer(daten.get("konto"))
    kontakt = db.session.get(Kontakt, rechnung.kontakt_id) if rechnung.kontakt_id else None
    if konto and kontakt is not None and kontakt.kundennummer == konto and _hat_konto(kontakt):
        return rechnung, None
    raise ValueError("weder Link noch Konto passen zum Beleg")


def _im_portal(kontakt: Kontakt) -> bool:
    """steuy hat diesen Kunden ins Portal gelegt. Nur zu solchen Kunden nimmt es Meldungen an:
    Was das Portal nie bekommen hat, kann dort auch niemand ausgelöst haben."""
    stand = db.session.get(PortalStand, ("kunde", str(kontakt.kundennummer)))
    return stand is not None and not stand.pruefsumme.startswith("!")


def _kontakt_aus(daten: dict) -> Kontakt:
    nummer = _nummer(daten.get("kundennummer"), 2**31)
    kontakt = (
        db.session.execute(
            select(Kontakt).where(Kontakt.kundennummer == nummer)
        ).scalar_one_or_none()
        if nummer
        else None
    )
    if kontakt is None or not kontakt.ist_kunde or not _im_portal(kontakt):
        raise ValueError("unbekannte Kundennummer")
    return kontakt


def nur_bildbloecke(daten: bytes) -> bytes:
    """Ein PNG ohne alles, was kein Bild ist (gepackte Texte, Farbprofile): Die könnten beim
    Auspacken riesig werden. Wie im Portal (portal/bild.py)."""
    kennung = b"\x89PNG\r\n\x1a\n"
    erlaubt = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"gAMA", b"sRGB", b"pHYs"}
    if not daten.startswith(kennung):
        raise ValueError("kein PNG")
    teile, stelle = [kennung], len(kennung)
    while stelle + 12 <= len(daten):
        laenge = int.from_bytes(daten[stelle : stelle + 4], "big")
        art = daten[stelle + 4 : stelle + 8]
        ende = stelle + 12 + laenge
        if ende > len(daten):
            break
        if art in erlaubt:
            teile.append(daten[stelle:ende])
        if art == b"IEND":
            return b"".join(teile)
        stelle = ende
    raise ValueError("unvollständiges PNG")


def _lies_unterschrift(roh) -> bytes:
    """Die Unterschrift noch einmal einlesen und neu speichern, auch wenn das Portal das schon
    getan hat: steuy verlässt sich auf nichts, was von dort kommt."""
    from PIL import Image

    if type(roh) is not str or len(roh) > MAX_UNTERSCHRIFT * 2:
        raise ValueError("Unterschrift fehlt oder ist zu groß")
    daten = nur_bildbloecke(base64.b64decode(roh, validate=True))
    if len(daten) > MAX_UNTERSCHRIFT:
        raise ValueError("Unterschrift zu groß")
    with Image.open(io.BytesIO(daten), formats=["PNG"]) as bild:
        if bild.width > 2000 or bild.height > 1000:
            raise ValueError("Unterschrift zu groß")
        grau = bild.convert("L")
    puffer = io.BytesIO()
    grau.save(puffer, format="PNG", optimize=True)
    return puffer.getvalue()


# ---------- Übernehmen ----------


def verarbeite(eintrag: dict) -> None:
    art, daten = eintrag.get("art"), eintrag.get("daten")
    if type(art) is not str or type(daten) is not dict:
        raise ValueError("Ereignis ohne Art oder Daten")
    behandler = {
        "abruf": _abruf,
        "angebot_entschieden": _angebot_entschieden,
        "zahlung_gemeldet": _zahlung_gemeldet,
        "anfrage": _anfrage,
        "code_versenden": _code_versenden,
        "konto_bestaetigen": _konto_bestaetigen,
        "konto_geloescht": _konto_geloescht,
        "plz_gesperrt": _plz_gesperrt,
    }.get(art)
    if behandler is None:
        raise ValueError("unbekanntes Ereignis")
    behandler(daten, eintrag.get("zeit"))


def _abruf(daten: dict, zeit) -> None:
    _rechnung, link = _rechnung_aus(daten)
    if link is None:
        return
    anzahl = _nummer(daten.get("abrufe"), 10**6) or 1
    link.abrufe = max(link.abrufe or 0, anzahl)
    link.zuletzt_abgerufen = _zeit(zeit, link.erstellt_am)


def _angebot_entschieden(daten: dict, zeit) -> None:
    rechnung, link = _rechnung_aus(daten)
    # Auch ein abgelehnter Versuch zählt: je Angebot nur wenige
    _verlange(("entscheidung", str(rechnung.id)), ("entscheidung-gesamt", ""))
    entscheidung = daten.get("entscheidung")
    if entscheidung not in ("angenommen", "abgelehnt"):
        raise ValueError("unbekannte Entscheidung")
    angenommen = entscheidung == "angenommen"
    # Das Portal meldet, welches PDF es dem Kunden ausgeliefert hat und über welche Summe. Nur
    # wenn das genau dieses Angebot ist, gilt die Entscheidung.
    if daten.get("pdf_sha256") != rechnung.pdf_sha256 or daten.get("summe_cent") not in (
        None,
        rechnung.summe_cent,
    ):
        raise ValueError("Entscheidung bezieht sich auf einen anderen Stand des Angebots")
    # Erst alles prüfen, dann erst die Unterschrift auspacken und irgendetwas anlegen
    if not kundenportal.kann_entscheiden(rechnung):
        raise ValueError("Angebot ist nicht mehr offen")
    name = _text(daten, "name", 200)
    if angenommen and not name:
        raise ValueError("Name fehlt")
    bild = None
    if angenommen and rechnung.unterschrift_verlangt:
        bild = _lies_unterschrift(daten.get("unterschrift"))
    link = link or kundenportal.link_fuer(rechnung)
    kundenportal.entscheide(
        link,
        angenommen,
        name,
        _mehrzeilig(daten, "kommentar", 2000),
        adresse=_adresse(daten) or "unbekannt",
        unterschrift=bild,
        zeitpunkt=_zeit(zeit, link.erstellt_am),
    )


def _zahlung_gemeldet(daten: dict, zeit) -> None:
    rechnung, _link = _rechnung_aus(daten)
    if not rechnung.ist_rechnung or rechnung.status not in ("offen", "teilbezahlt"):
        raise ValueError("für diesen Beleg ist nichts offen")
    schon = db.session.execute(
        select(Zahlungsmeldung.id).where(
            Zahlungsmeldung.rechnung_id == rechnung.id, Zahlungsmeldung.status == "offen"
        )
    ).first()
    if schon:
        return
    _verlange(("zahlung", str(rechnung.id)), ("zahlung-gesamt", ""))
    wann = _zeit(zeit)
    wert = daten.get("datum")
    try:
        datum = date.fromisoformat(wert[:10]) if type(wert) is str else wann.date()
    except ValueError:
        datum = wann.date()
    datum = min(max(datum, rechnung.rechnungsdatum - timedelta(days=365)), date.today())
    # Der Betrag kommt nie aus dem Portal: Gemeldet ist, was hier offen ist
    meldung = Zahlungsmeldung(
        rechnung_id=rechnung.id,
        datum=datum,
        betrag_cent=kundenportal.zu_zahlen_cent(rechnung),
        hinweis=_text(daten, "hinweis", 300) or None,
        gemeldet_am=wann,
    )
    db.session.add(meldung)
    protokolliere(
        "zahlung_gemeldet_portal",
        objekt_typ="rechnung",
        objekt_id=rechnung.id,
        details={"datum": datum.isoformat(), "hinweis": meldung.hinweis},
    )
    benachrichtigungen.melde(
        "zahlung_gemeldet",
        f"Zahlung zu {rechnung.nummer} gemeldet",
        kunde=rechnung.empfaenger_name,
        nachricht=meldung.hinweis,
        objekt_id=rechnung.id,
    )
    db.session.commit()
    _melde_inhaber(
        f"Zahlung gemeldet zu {rechnung.nummer}",
        f"{rechnung.empfaenger_name or 'Dein Kunde'} meldet im Kundenportal, die Rechnung "
        f"{rechnung.nummer} am {datum.strftime('%d.%m.%Y')} bezahlt zu haben.\n\n"
        "Das ist nur ein Hinweis. Als bezahlt gilt die Rechnung erst, wenn du den Eingang auf "
        "dem Konto gesehen und die Zahlung in steuy erfasst hast.\n"
        + (
            "\nVom Kunden eingegeben (nicht von steuy):\n"
            + kundenportal._zitat("Hinweis: " + meldung.hinweis)
            + "\n"
            if meldung.hinweis
            else ""
        ),
    )


def _anfrage(daten: dict, zeit) -> None:
    gewerbe = aktuelles_gewerbe()
    kontakt = _kontakt_aus(daten)
    if not gewerbe.portal_anfragen or not _hat_konto(kontakt):
        raise ValueError("Anfragen sind nicht eingeschaltet oder der Kunde hat kein Konto")
    text = _mehrzeilig(daten, "text", 3000)
    if not text:
        raise ValueError("leere Anfrage")
    _verlange(("anfrage", str(kontakt.id)), ("anfrage-gesamt", ""))
    anfrage = Kundenanfrage(
        kontakt_id=kontakt.id,
        betreff=_text(daten, "betreff", 120) or None,
        text=text,
        eingegangen_am=_zeit(zeit),
    )
    db.session.add(anfrage)
    protokolliere("kundenanfrage", objekt_typ="kontakt", objekt_id=kontakt.id)
    db.session.flush()
    benachrichtigungen.melde(
        "anfrage",
        "Neue Anfrage",
        kunde=kontakt.name,
        nachricht=anfrage.betreff or text,
        objekt_id=anfrage.id,
    )
    db.session.commit()
    _melde_inhaber(
        f"Anfrage von {kontakt.name}",
        f"{kontakt.name} (Kundennummer {kontakt.kundennummer}) fragt im Kundenportal ein "
        "Angebot an. Du findest die Anfrage in steuy unter Angebote → Anfragen.\n\n"
        "Vom Kunden eingegeben (nicht von steuy):\n"
        + kundenportal._zitat("Betreff: " + (anfrage.betreff or "–"))
        + "\n"
        + kundenportal._zitat(text)
        + "\n",
    )


def _abgelaufen(wert) -> bool:
    try:
        bis = datetime.fromisoformat(wert) if type(wert) is str else None
    except ValueError:
        return False
    if bis is None:
        return False
    return (bis if bis.tzinfo else bis.replace(tzinfo=UTC)) < datetime.now(UTC)


def _kontocode_hash(kontakt: Kontakt, code: str) -> str:
    """Hängt auch an der E-Mail-Adresse: Wird sie geändert, gilt kein offener Code mehr."""
    from app.services.anmeldung import _hash

    adresse = (kontakt.email or "").strip().lower()
    return _hash(f"{kontakt.id}:{adresse}:{code}", "portal-kontocode")


def _code_versenden(daten: dict, zeit) -> None:
    """Der Kunde will sich im Portal anmelden oder ein Konto anlegen. Text und Empfänger legt
    steuy fest: fester Wortlaut, und nur an die Adresse, die hier zum Kunden hinterlegt ist.

    Anmelden: Den Code hat das Portal erzeugt, steuy verschickt ihn. Wer das Portal übernimmt,
    sieht dort ohnehin alles, was das Konto zeigt.

    Konto anlegen: Den Code erzeugt steuy selbst und behält seine Prüfsumme. Ein neues Konto
    öffnet dem Portal alle Belege des Kunden. Das darf nur geschehen, wenn der Kunde den Code
    aus seinem Postfach wirklich eingibt (siehe _konto_bestaetigen)."""
    from app.services.mail import MailFehler, sende
    from app.services.portalabgleich import konto_erlaubt

    gewerbe = aktuelles_gewerbe()
    kontakt = _kontakt_aus(daten)
    zweck = daten.get("zweck")
    if zweck not in ("anmelden", "konto"):
        raise ValueError("Zweck ungültig")
    jetzt = datetime.now(UTC)
    if jetzt - _zeit(zeit) > CODE_GUELTIG or _abgelaufen(daten.get("gueltig_bis")):
        return  # zu alt (steuy war nicht erreichbar): Der Code gilt nicht mehr
    if not konto_erlaubt(kontakt, gewerbe):
        raise ValueError("für diesen Kunden ist kein Konto erlaubt")
    if zweck == "anmelden":
        code = daten.get("code")
        if type(code) is not str or not CODE.fullmatch(code):
            raise ValueError("Code ungültig")
        if kontakt.portal_konto_seit is None:
            raise ValueError("Anmeldecode für einen Kunden ohne Konto")
    # Eigene Bremse, falls das Portal seine nicht mehr einhält. Eine Bitte um einen Code kann
    # jeder Besucher des Portals auslösen: Zu viele davon sind kein Zeichen für ein Portal in
    # fremder Hand.
    if zweck == "konto":
        topf = "kontocode"
    else:
        topf = "code-bekannt" if daten.get("geraet_bekannt") is True else "code"
    _verlange((topf, str(kontakt.id)), (f"{topf}-gesamt", ""), flut=False)
    if zweck == "konto":
        # (Meint steuy, es gäbe schon ein Konto, das Portal aber nicht, ist die Meldung über
        # das Löschen verloren gegangen. Dann legt der Kunde es hiermit neu an.)
        code = f"{secrets.randbelow(10**8):08d}"
        # Es gilt immer nur der neueste Code: So lässt sich eine Eingabe nie gegen mehrere
        # Codes zugleich prüfen
        db.session.execute(delete(PortalCode).where(PortalCode.kontakt_id == kontakt.id))
        db.session.add(
            PortalCode(
                kontakt_id=kontakt.id,
                code_hash=_kontocode_hash(kontakt, code),
                gueltig_bis=jetzt + CODE_GUELTIG,
            )
        )
        db.session.commit()
    anlass = (
        "Sie möchten sich im Kundenportal anmelden."
        if zweck == "anmelden"
        else "Sie möchten ein Kundenkonto anlegen."
    )
    text = (
        f"Guten Tag,\n\n{anlass} Ihr Code lautet:\n\n    {code[:4]} {code[4:]}\n\n"
        "Er gilt zehn Minuten. Haben Sie keinen Code angefordert, müssen Sie nichts tun: "
        "Ohne den Code kommt niemand in Ihr Konto.\n\n"
        f"{gewerbe.name}\n"
    )
    try:
        sende(
            an=kontakt.email.strip(),
            betreff=f"Ihr Code für das Kundenportal von {gewerbe.name}",
            text=text,
        )
    except MailFehler:
        current_app.logger.warning("Code für Kunde %s nicht versendet", kontakt.id)


def _konto_bestaetigen(daten: dict, _zeit_) -> None:
    """Der Kunde hat im Portal den Code für sein neues Konto eingetippt. Das Portal reicht die
    Eingabe nur weiter, geprüft wird hier: höchstens fünf Eingaben je Code, gezählt in einem
    Schritt der Datenbank, bevor verglichen wird."""
    from app.services.portalabgleich import konto_erlaubt, melde_kunde

    kontakt = _kontakt_aus(daten)
    vorgang = daten.get("vorgang")
    if type(vorgang) is not str or not VORGANG.fullmatch(vorgang):
        raise ValueError("Vorgang ungültig")
    eingabe = daten.get("code")
    jetzt = datetime.now(UTC)
    # Über der Grenze geschieht nichts mehr, auch kein Aufruf des Portals
    _verlange(("kontoversuch", str(kontakt.id)), ("kontoversuch-gesamt", ""))
    angelegt = False
    if konto_erlaubt(kontakt, aktuelles_gewerbe()):
        offen = (PortalCode.kontakt_id == kontakt.id) & (PortalCode.gueltig_bis > jetzt)
        gebucht = db.session.execute(
            update(PortalCode)
            .where(offen, PortalCode.versuche < MAX_CODEVERSUCHE)
            .values(versuche=PortalCode.versuche + 1)
            .returning(PortalCode.code_hash)
        ).scalars()
        gueltige = list(gebucht)
        db.session.commit()
        if gueltige and type(eingabe) is str and CODE.fullmatch(eingabe):
            soll = _kontocode_hash(kontakt, eingabe)
            angelegt = any([hmac.compare_digest(soll, h) for h in gueltige])
    schon = kontakt.portal_konto_seit is not None
    if angelegt and schon:
        # steuy kennt das Konto schon (das Portal hatte es verloren): kein zweites „neues Konto“
        db.session.execute(delete(PortalCode).where(PortalCode.kontakt_id == kontakt.id))
        db.session.commit()
    elif angelegt:
        db.session.execute(delete(PortalCode).where(PortalCode.kontakt_id == kontakt.id))
        kontakt.portal_konto_seit = jetzt
        protokolliere("kundenkonto_angelegt", objekt_typ="kontakt", objekt_id=kontakt.id)
        benachrichtigungen.melde(
            "konto_angelegt", "Neues Kundenkonto", kunde=kontakt.name, objekt_id=kontakt.id
        )
        db.session.commit()
        _melde_inhaber(
            f"Neues Kundenkonto: {kontakt.name}",
            f"{kontakt.name} (Kundennummer {kontakt.kundennummer}) hat im Kundenportal ein "
            "Kundenkonto angelegt und dafür den Code aus der E-Mail eingegeben, die steuy an "
            "die hinterlegte Adresse geschickt hat.\n\nAb jetzt sieht der Kunde dort alle "
            "seine festgeschriebenen Rechnungen, Angebote und Zahlungen. Am Kontakt in steuy "
            "kannst du das Konto sperren.\n",
            immer=True,  # so selten wie echte Kontoanlagen, und zu wichtig zum Weglassen
        )
    # Dem Portal das Ergebnis sagen. Klappt das nicht, läuft die Eingabe dort ab und der Kunde
    # versucht es noch einmal; das Konto selbst kommt mit dem nächsten Abgleich an.
    try:
        with frist(15):
            if angelegt:
                melde_kunde(kontakt)
            ruf(
                "PUT",
                f"/sync/v1/kunden/{kontakt.kundennummer}/konto",
                {"vorgang": vorgang, "ergebnis": "angelegt" if angelegt else "falsch"},
            )
    except PortalFehler:
        current_app.logger.warning("Ergebnis der Kontoanlage nicht ans Portal gemeldet")


def _konto_geloescht(daten: dict, _zeit_) -> None:
    """Der Kunde hat sein Konto im Portal gelöscht."""
    kontakt = _kontakt_aus(daten)
    if kontakt.portal_konto_seit is None:
        return
    _verlange(("kontoende", str(kontakt.id)))
    kontakt.portal_konto_seit = None
    protokolliere("kundenkonto_geloescht", objekt_typ="kontakt", objekt_id=kontakt.id)
    benachrichtigungen.melde(
        "konto_geloescht", "Kundenkonto gelöscht", kunde=kontakt.name, objekt_id=kontakt.id
    )
    db.session.commit()


def _plz_gesperrt(daten: dict, _zeit_) -> None:
    """Im Portal wurde zu einem Link zu oft die falsche Postleitzahl eingegeben."""
    _rechnung, link = _rechnung_aus(daten)
    if link is None:
        return
    _verlange(("sperre-gesamt", ""))
    link.gesperrt_am = datetime.now(UTC)
    protokolliere(
        "kundenlink_plz_endgueltig_gesperrt",
        objekt_typ="rechnung",
        objekt_id=link.rechnung_id,
        details={"ueber": "kundenportal"},
    )
    kundenportal.melde_linksperre(link)
    db.session.commit()
    if im_rahmen("mail-inhaber"):
        kundenportal._melde_sperre(link)


def _melde_inhaber(betreff: str, text: str, immer: bool = False) -> None:
    """Mail an den Inhaber. Insgesamt begrenzt: Ein Portal in fremder Hand soll das Postfach
    nicht fluten und das Mailkonto nicht in eine Sperre treiben."""
    from app.services.mail import MailFehler, eingerichtet, sende

    gewerbe = aktuelles_gewerbe()
    if not (eingerichtet() and gewerbe.email):
        return
    if not immer and not im_rahmen("mail-inhaber"):
        return
    try:
        sende(an=gewerbe.email, betreff=betreff, text=text)
    except MailFehler:
        current_app.logger.warning("Meldung an den Inhaber nicht versendet")
