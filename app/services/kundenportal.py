"""Kundenportal: persönliche Links zu Belegen.

Ein Link enthält einen zufälligen Schlüssel (192 Bit). Wer ihn kennt, sieht genau diesen einen
Beleg: Status, Positionen, PDF, E-Rechnung und Zahlungsdaten, bei Angeboten zusätzlich
„Annehmen“ und „Ablehnen“. Optional fragt steuy vorher die Postleitzahl des Empfängers ab, falls
eine Mail weitergeleitet wird. Links lassen sich jederzeit sperren und neu erzeugen.
"""

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, date, datetime

from flask import current_app, request
from sqlalchemy import select

from app.extensions import db
from app.models import Kundenlink, Mahnung, Rechnung
from app.services import benachrichtigungen
from app.services.einrichtung import aktuelles_gewerbe
from app.services.geheimnis import entschluessele, verschluessele
from app.services.protokoll import protokolliere

PORTAL_BELEGARTEN = ("rechnung", "angebot", "korrektur", "lieferschein")
# Die PLZ hat nur wenige tausend mögliche Werte. Die Sperre je Adresse (15 Minuten) lässt sich
# mit wechselnden Adressen umgehen, deshalb ist nach so vielen falschen Eingaben insgesamt der
# Link selbst dauerhaft gesperrt. Ein neuer Link kommt nur aus steuy.
MAX_PLZ_FEHLER = 20


class PortalFehler(ValueError):
    pass


def _hash(schluessel: str) -> str:
    return hashlib.sha256(schluessel.encode()).hexdigest()


# ---------- Einstellungen ----------


def oeffentliche_adresse() -> str:
    """Adresse, unter der Kunden steuy erreichen (Einstellung, sonst BASIS_URL)."""
    gewerbe = aktuelles_gewerbe()
    adresse = (gewerbe.oeffentliche_adresse if gewerbe else None) or current_app.config.get(
        "BASIS_URL", ""
    )
    return (adresse or "").strip().rstrip("/")


def getrennt(gewerbe=None) -> bool:
    """Das getrennte Kundenportal ist verbunden und eingeschaltet (docs/kundenportal-dienst.md): Die
    Links zeigen dann dorthin, und die eingebauten Seiten unter /k/ sind abgeschaltet."""
    gewerbe = gewerbe or aktuelles_gewerbe()
    return bool(
        gewerbe and gewerbe.portal_aktiv and gewerbe.portal_adresse and gewerbe.portal_schluessel
    )


def aktiv() -> bool:
    gewerbe = aktuelles_gewerbe()
    if getrennt(gewerbe):
        return bool(gewerbe.kundenportal)
    return bool(gewerbe and gewerbe.kundenportal and oeffentliche_adresse())


# ---------- Links verwalten ----------


def _passt(rechnung: Rechnung) -> bool:
    return rechnung.belegart in PORTAL_BELEGARTEN and not rechnung.ist_entwurf


def aktueller_link(rechnung: Rechnung) -> Kundenlink | None:
    return (
        db.session.execute(
            select(Kundenlink)
            .where(Kundenlink.rechnung_id == rechnung.id, Kundenlink.gesperrt_am.is_(None))
            .order_by(Kundenlink.id.desc())
        )
        .scalars()
        .first()
    )


def erzeuge_link(rechnung: Rechnung, nutzer_id: int | None = None) -> Kundenlink:
    if not _passt(rechnung):
        raise PortalFehler("Nur festgeschriebene Belege lassen sich freigeben.")
    schluessel = secrets.token_urlsafe(24)
    link = Kundenlink(
        rechnung_id=rechnung.id,
        schluessel_hash=_hash(schluessel),
        schluessel_geheim=verschluessele(schluessel),
    )
    db.session.add(link)
    db.session.flush()
    protokolliere(
        "kundenlink_erzeugt", nutzer_id=nutzer_id, objekt_typ="rechnung", objekt_id=rechnung.id
    )
    # Sofort sichern: Der Link steht gleich im Mailtext, auch wenn die Anfrage danach abbricht
    db.session.commit()
    return link


def link_fuer(rechnung: Rechnung, nutzer_id: int | None = None) -> Kundenlink:
    """Vorhandenen aktiven Link nehmen oder einen neuen anlegen."""
    return aktueller_link(rechnung) or erzeuge_link(rechnung, nutzer_id)


def url(link: Kundenlink) -> str | None:
    schluessel = entschluessele(link.schluessel_geheim)
    if not schluessel:
        return None
    gewerbe = aktuelles_gewerbe()
    if getrennt(gewerbe):
        return f"{gewerbe.portal_adresse.rstrip('/')}/b/{schluessel}"
    basis = oeffentliche_adresse()
    if not basis:
        return None
    return f"{basis}/k/{schluessel}"


def url_fuer(rechnung: Rechnung, nutzer_id: int | None = None) -> str | None:
    """Link für E-Mails. None, wenn das Portal aus ist oder der Beleg nicht passt."""
    if not aktiv() or not _passt(rechnung):
        return None
    return url(link_fuer(rechnung, nutzer_id))


def sperre(link: Kundenlink, nutzer_id: int) -> None:
    link.gesperrt_am = datetime.now(UTC)
    protokolliere(
        "kundenlink_gesperrt",
        nutzer_id=nutzer_id,
        objekt_typ="rechnung",
        objekt_id=link.rechnung_id,
    )


def neuer_link(rechnung: Rechnung, nutzer_id: int) -> Kundenlink:
    """Alten Link sperren (z. B. an die falsche Adresse geschickt) und einen neuen erzeugen."""
    alt = aktueller_link(rechnung)
    if alt:
        sperre(alt, nutzer_id)
    return erzeuge_link(rechnung, nutzer_id)


# ---------- Zugriff des Kunden ----------


def finde(schluessel: str) -> Kundenlink | None:
    """Nur aktive Links zu festgeschriebenen Belegen. Unbekannt und gesperrt sehen gleich aus."""
    if not schluessel or len(schluessel) > 100:
        return None
    # Portal ausgeschaltet heißt: Kein Link geht mehr, auch keiner aus alten Mails. Ist das
    # getrennte Kundenportal verbunden, gibt es die Seiten hier in steuy gar nicht mehr.
    gewerbe = aktuelles_gewerbe()
    if not gewerbe or not gewerbe.kundenportal or getrennt(gewerbe):
        return None
    link = db.session.execute(
        select(Kundenlink).where(Kundenlink.schluessel_hash == _hash(schluessel))
    ).scalar_one_or_none()
    if not link or not link.aktiv or not _passt(link.rechnung):
        return None
    return link


def plz_noetig(link: Kundenlink) -> bool:
    gewerbe = aktuelles_gewerbe()
    return bool(gewerbe.kundenportal_plz and (link.rechnung.empfaenger_plz or "").strip())


def _plz(text: str | None) -> str:
    return "".join((text or "").split()).upper()


def pruefe_plz(link: Kundenlink, eingabe: str, ip: str = "unbekannt") -> bool:
    """Vergleicht in konstanter Zeit. Sperrt nach zu vielen Fehlversuchen für 15 Minuten, und
    zwar je Link und Adresse wie bei der Anmeldung (app/domain/sperre.py): Wer fremd rät,
    sperrt nicht den echten Kunden aus."""
    from app.domain.sperre import gesperrt
    from app.services.anmeldung import _fehlversuche, _hash, _merke, absender_hash

    jetzt = datetime.now(UTC)
    # Eigener Zählerbereich: Falsche Postleitzahlen sperren nicht die Anmeldung und umgekehrt
    link_hash, ip_hash = _hash(str(link.id), "kundenlink"), absender_hash(ip, bereich="portal")
    if gesperrt(
        _fehlversuche(jetzt, email_hash=link_hash, ip_hash=ip_hash),
        _fehlversuche(jetzt, seit_erfolg=False, ip_hash=ip_hash),
        jetzt,
        _fehlversuche(jetzt, email_hash=link_hash),
    ):
        raise PortalFehler("Zu viele Versuche. Bitte in 15 Minuten erneut versuchen.")
    # Als Bytes vergleichen: compare_digest wirft bei Text mit Umlauten einen Fehler
    richtig = hmac.compare_digest(
        _plz(eingabe).encode(), _plz(link.rechnung.empfaenger_plz).encode()
    )
    _merke(link_hash, ip_hash, richtig, jetzt)
    if not richtig and len(_fehlversuche(jetzt, email_hash=link_hash, ip_hash=ip_hash)) == 5:
        protokolliere("kundenlink_plz_gesperrt", objekt_typ="rechnung", objekt_id=link.rechnung_id)
    endgueltig = False
    # Der Zähler läuft über die ganze Lebenszeit des Links, auch über richtige Eingaben hinweg:
    # Sonst bekäme, wer rät, nach jedem Besuch des echten Kunden wieder neue Versuche.
    if not richtig:
        # Zählt in der Datenbank hoch, damit gleichzeitige Versuche nicht verloren gehen
        link.fehlversuche = Kundenlink.fehlversuche + 1
        db.session.flush()
        db.session.refresh(link)
        if link.fehlversuche >= MAX_PLZ_FEHLER:
            link.gesperrt_am = jetzt
            endgueltig = True
            protokolliere(
                "kundenlink_plz_endgueltig_gesperrt",
                objekt_typ="rechnung",
                objekt_id=link.rechnung_id,
                details={"fehlversuche": link.fehlversuche},
            )
            melde_linksperre(link)
    db.session.commit()
    if endgueltig:
        _melde_sperre(link)
    return richtig


def melde_linksperre(link: Kundenlink) -> None:
    benachrichtigungen.melde(
        "link_gesperrt",
        f"Kundenlink zu {link.rechnung.nummer} gesperrt (zu oft falsche Postleitzahl)",
        kunde=link.rechnung.empfaenger_name,
        objekt_id=link.rechnung_id,
    )


def _melde_sperre(link: Kundenlink) -> None:
    """Mail an das eigene Postfach: Jemand hat die PLZ zu einem Link durchprobiert."""
    from app.services.mail import MailFehler, eingerichtet, sende

    gewerbe = aktuelles_gewerbe()
    if not (eingerichtet() and gewerbe and gewerbe.email):
        return
    nummer = link.rechnung.nummer
    text = (
        f"Zum Kundenlink von {nummer} wurde {MAX_PLZ_FEHLER}-mal eine falsche Postleitzahl "
        "eingegeben. steuy hat den Link deshalb dauerhaft gesperrt.\n\n"
        "War es dein Kunde, erzeugst du am Beleg unter „Kundenlink“ einen neuen Link und "
        "schickst ihn noch einmal. Sonst musst du nichts tun.\n"
    )
    try:
        sende(an=gewerbe.email, betreff=f"Kundenlink zu {nummer} gesperrt", text=text)
    except MailFehler:
        current_app.logger.warning("Meldung zur Linksperre %s nicht versendet", link.id)


def merke_abruf(link: Kundenlink) -> None:
    link.abrufe += 1
    link.zuletzt_abgerufen = datetime.now(UTC)
    db.session.commit()


# ---------- Anzeige ----------


@dataclass(frozen=True)
class Status:
    text: str
    art: str  # offen, ok, warnung, fehler, neutral


def status(rechnung: Rechnung, heute: date | None = None) -> Status:
    heute = heute or date.today()
    if rechnung.belegart == "angebot":
        if rechnung.status == "angenommen":
            return Status("Angenommen", "ok")
        if rechnung.status == "abgelehnt":
            return Status("Abgelehnt", "neutral")
        if rechnung.gueltig_bis and rechnung.gueltig_bis < heute:
            return Status("Abgelaufen", "neutral")
        return Status("Offen", "offen")
    if rechnung.belegart == "korrektur":
        return Status("Rechnungskorrektur", "neutral")
    if rechnung.belegart == "lieferschein":
        return Status("Lieferschein", "neutral")
    if rechnung.status == "storniert":
        return Status("Storniert", "neutral")
    if rechnung.status == "bezahlt":
        return Status("Bezahlt", "ok")
    if rechnung.faellig_am and rechnung.faellig_am < heute and rechnung.offen_cent > 0:
        return Status("Überfällig", "fehler")
    if rechnung.status == "teilbezahlt":
        return Status("Teilweise bezahlt", "warnung")
    return Status("Offen", "offen")


def mahnungen(rechnung: Rechnung) -> list[Mahnung]:
    """Mahnungen, die der Kunde sehen soll. Nach einem Storno keine mehr: Sie gelten nicht."""
    if rechnung.status == "storniert":
        return []
    return [m for m in rechnung.aktive_mahnungen if m.pdf_sha256]


def pauschale_cent(rechnung: Rechnung) -> int:
    """Verzugspauschale aus der jüngsten gültigen Mahnung, solange noch etwas offen ist."""
    if rechnung.offen_cent <= 0 or not rechnung.aktive_mahnungen:
        return 0
    return max(rechnung.aktive_mahnungen, key=lambda m: m.stufe).pauschale_cent


def zu_zahlen_cent(rechnung: Rechnung) -> int:
    """Was der Kunde laut letzter Mahnung zahlen soll: offener Rest plus Pauschale."""
    return rechnung.offen_cent + pauschale_cent(rechnung)


def kann_entscheiden(rechnung: Rechnung, heute: date | None = None) -> bool:
    heute = heute or date.today()
    return (
        rechnung.belegart == "angebot"
        and rechnung.status == "offen"
        and not (rechnung.gueltig_bis and rechnung.gueltig_bis < heute)
    )


def entscheide(
    link: Kundenlink,
    angenommen: bool,
    name: str,
    kommentar: str,
    adresse: str | None = None,
    unterschrift: bytes | None = None,
    zeitpunkt: datetime | None = None,
) -> None:
    """Der Kunde nimmt ein Angebot an oder lehnt es ab. Danach ist es nicht mehr änderbar.
    Kommt die Entscheidung aus dem getrennten Kundenportal, bringt sie die Adresse des Kunden,
    den Zeitpunkt und gegebenenfalls die Unterschrift (ein geprüftes Bild) mit."""
    from app.services import ablage
    from app.services.rechnungen import sperre

    # Zeile sperren: Bei zwei gleichzeitigen Klicks (annehmen und ablehnen) gewinnt genau einer
    angebot = link.rechnung
    sperre(angebot)
    if not kann_entscheiden(angebot):
        raise PortalFehler("Dieses Angebot kann nicht mehr online angenommen werden.")
    name = " ".join((name or "").split())[:200]
    if angenommen and not name:
        raise PortalFehler("Bitte geben Sie Ihren Namen an.")
    if angenommen and angebot.unterschrift_verlangt and not unterschrift:
        raise PortalFehler("Dieses Angebot braucht eine Unterschrift.")
    if adresse is None:
        adresse = request.remote_addr if request else None
    # Erst jetzt, nach allen Prüfungen, kommt die Unterschrift in die Ablage
    unterschrift_sha256 = ablage.speichere(unterschrift) if angenommen and unterschrift else None
    angebot.status = "angenommen" if angenommen else "abgelehnt"
    link.entschieden_am = zeitpunkt or datetime.now(UTC)
    link.entschieden_von = name or None
    link.kommentar = (kommentar or "").strip()[:2000] or None
    link.unterschrift_sha256 = unterschrift_sha256
    link.entschieden_adresse = (adresse or "")[:60] or None
    protokolliere(
        f"angebot_{angebot.status}_online",
        objekt_typ="rechnung",
        objekt_id=angebot.id,
        details={
            "name": link.entschieden_von,
            "kommentar": link.kommentar,
            "ip": link.entschieden_adresse,
            "unterschrift": unterschrift_sha256,
            "pdf": angebot.pdf_sha256,
        },
    )
    benachrichtigungen.melde(
        f"angebot_{angebot.status}",
        f"Angebot {angebot.nummer} {angebot.status}",
        kunde=angebot.empfaenger_name or link.entschieden_von,
        nachricht=link.kommentar,
        objekt_id=angebot.id,
    )
    db.session.commit()
    _benachrichtige(angebot, link)


def _zitat(text: str) -> str:
    zeilen = [z.strip() for z in text.splitlines() if z.strip()]
    return "\n".join(f"> {z}" for z in zeilen) or ">"


def _benachrichtige(angebot: Rechnung, link: Kundenlink) -> None:
    """Kurze Mail an das eigene Postfach. Fehlt der Mailversand, steht es trotzdem im Beleg."""
    from app.services.mail import MailFehler, eingerichtet, sende

    gewerbe = aktuelles_gewerbe()
    if not (eingerichtet() and gewerbe.email):
        return
    ergebnis = "angenommen" if angebot.status == "angenommen" else "abgelehnt"
    text = (
        f"{angebot.empfaenger_name or 'Dein Kunde'} hat das Angebot {angebot.nummer} "
        f"online {ergebnis}.\n\n"
        # Name und Nachricht hat der Kunde frei eingetippt. Als Zitat gekennzeichnet, damit
        # nichts davon wie ein Hinweis von steuy aussieht (z. B. ein fremder Link).
        "Vom Kunden eingegeben (nicht von steuy):\n"
        f"{_zitat('Name: ' + (link.entschieden_von or '–'))}\n"
        f"{_zitat('Nachricht: ' + (link.kommentar or '–'))}\n"
    )
    if angebot.status == "angenommen":
        text += "\nIn steuy kannst du daraus jetzt mit einem Klick die Rechnung erstellen.\n"
    try:
        sende(an=gewerbe.email, betreff=f"Angebot {angebot.nummer} {ergebnis}", text=text)
    except MailFehler:
        current_app.logger.warning("Benachrichtigung zum Angebot %s nicht versendet", angebot.id)
