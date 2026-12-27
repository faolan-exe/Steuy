"""Abgleich mit dem getrennten Kundenportal (docs/kundenportal-dienst.md).

Grundsatz: steuy holt und bringt. Nur steuy baut Verbindungen auf, das Portal ruft nie zurück
und kennt keine Zugangsdaten von steuy. Zwei Richtungen:

- **Hinschieben** (dieses Modul): Firma, Kunden, freigegebene Belege mit ihren Dateien und die
  Kundenlinks. Übertragen wird nur, was sich seit dem letzten Mal geändert hat (Prüfsumme je
  Eintrag).
- **Abholen** (portalereignisse.py): was Kunden im Portal getan haben. Alles von dort ist eine
  Eingabe von außen und wird geprüft wie ein Formular eines Fremden.

Die Verbindung selbst (Adresse, Signatur, Fristen) steht in portalverbindung.py.
"""

import contextlib
import hashlib
import json
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from flask import current_app
from sqlalchemy import delete, exists, func, or_, select, text, update

from app.domain.rechnung import menge_als_text
from app.extensions import db
from app.models import (
    Gewerbe,
    Kontakt,
    Kundenanfrage,
    Kundenlink,
    PortalCode,
    PortalStand,
    Rechnung,
    Zahlungsmeldung,
)
from app.services import ablage, kundenportal
from app.services.einrichtung import aktuelles_gewerbe
from app.services.geheimnis import entschluessele, verschluessele
from app.services.portalereignisse import hole_ereignisse, verarbeite  # noqa: F401
from app.services.portalverbindung import (  # noqa: F401
    PortalAblehnung,
    PortalFehler,
    eingerichtet,
    frist,
    pruefe_adresse,
    ruf,
    signatur,
    ursprung,
    verbunden,
    zustand,
)
from app.services.protokoll import protokolliere

MIN_SCHLUESSEL = 32
ABGELEHNT = "!"  # Vorsatz einer Prüfsumme: Das Portal hat diesen Stand nicht angenommen
ZU_GROSS = "#"  # ebenso, aber wegen der Größe: Das ändert sich nicht von selbst
NEU_VERSUCHEN = timedelta(hours=1)  # danach bekommt ein abgelehnter Eintrag eine neue Chance
# Wie lange ein nicht angenommener Eintrag liegen bleibt, bevor steuy ihn wieder versucht
WARTEN = {ABGELEHNT: NEU_VERSUCHEN, ZU_GROSS: timedelta(days=1)}
SPERRE = 7_368_994_201  # Kennzahl der Sperre in der Datenbank: ein Abgleich zur selben Zeit


_pause_bis = 0.0  # bis dahin wartet der Mailversand nicht aufs Portal (nach einem Fehlschlag)


class PortalBeschaeftigt(PortalFehler):
    """Ein anderer Abgleich läuft gerade."""


# ---------- Einstellungen ----------


def speichere_einstellungen(gewerbe: Gewerbe, daten: dict, nutzer_id: int) -> list[str]:
    """Adresse, Schlüssel und Schalter. Ein leeres Schlüsselfeld behält den gespeicherten, außer
    die Adresse zeigt auf einen anderen Server (anderer Name, Port oder anderes Schema): Dann
    muss der Schlüssel neu eingegeben werden, sonst ginge der Nachweis des alten an das neue
    Ziel. Wird das Portal ausgeschaltet oder gewechselt, räumt steuy das bisherige leer."""
    geaendert = []
    adresse = (daten.get("portal_adresse") or "").strip()
    adresse = pruefe_adresse(adresse) if adresse else None
    schluessel = (daten.get("portal_schluessel") or "").strip()
    if schluessel and schluessel == gewerbe.portal_schluessel:
        schluessel = ""  # Feld fehlte in der Anfrage, das Formular lieferte den gespeicherten Wert
    if schluessel and len(schluessel) < MIN_SCHLUESSEL:
        raise PortalFehler("Der Kopplungsschlüssel ist zu kurz. Bitte vollständig einfügen.")
    anderer_server = (adresse or "") != ursprung(gewerbe.portal_adresse)
    if adresse and anderer_server and gewerbe.portal_schluessel and not schluessel:
        raise PortalFehler("Für eine andere Adresse bitte den Kopplungsschlüssel neu eingeben.")
    einschalten = bool(daten.get("portal_aktiv"))
    if einschalten and not (adresse and (schluessel or gewerbe.portal_schluessel)):
        raise PortalFehler("Zum Einschalten fehlen Adresse und Kopplungsschlüssel.")
    wechsel = anderer_server or bool(schluessel)
    war_aktiv = bool(gewerbe.portal_aktiv)
    if eingerichtet(gewerbe) and _liegt_etwas_im_portal() and (wechsel or not einschalten):
        # Erst ausschalten und festschreiben: Ein Abgleich, der gerade läuft, hört dann auf.
        # Dann, wenn kein Abgleich mehr läuft, mit den bisherigen Angaben aufräumen.
        gewerbe.portal_aktiv = False
        db.session.commit()
        geleert = False
        with allein(10) as frei:
            if frei:
                geleert = leere_portal()
        if not geleert and anderer_server:
            # Das bisherige Portal erreicht steuy danach nicht mehr: Dort bleibt alles liegen
            geaendert.append("portal_nicht_geleert")
        elif not geleert:
            # Dasselbe Portal: Vor der nächsten Übertragung wird es geleert
            merke_leeren()
            geaendert.append("portal_leeren_spaeter")
    if adresse != gewerbe.portal_adresse:
        gewerbe.portal_adresse = adresse
        geaendert.append("portal_adresse")
        if adresse is None:
            gewerbe.portal_schluessel = None
    if schluessel:
        gewerbe.portal_schluessel = verschluessele(schluessel)
        geaendert.append("portal_schluessel")
    if wechsel:
        # Ein anderes Portal: Was dort liegt, kennt steuy nicht. Vor der ersten Übertragung
        # wird es geleert, und die Ereignisse beginnen von vorn.
        db.session.execute(delete(PortalStand))
        gewerbe.portal_ereignis_nr = 0
    hinweis = (daten.get("portal_datenschutz") or "").strip()[:20000] or None
    if hinweis != gewerbe.portal_datenschutz:
        gewerbe.portal_datenschutz = hinweis
        geaendert.append("portal_datenschutz")
    gewerbe.portal_aktiv = war_aktiv
    for feld in ("portal_aktiv", "portal_konten", "portal_anfragen"):
        wert = bool(daten.get(feld))
        if getattr(gewerbe, feld) != wert:
            setattr(gewerbe, feld, wert)
            geaendert.append(feld)
            if feld == "portal_aktiv" and wert:
                gewerbe.portal_fehler = None
                if not gewerbe.kundenportal:
                    # Einschalten heißt: Die Mails bekommen den Link ins Portal. Wer das nicht
                    # will, schaltet den Link unter Einstellungen → Rechnungen wieder ab.
                    gewerbe.kundenportal = True
                    geaendert.append("kundenportal")
    if gewerbe.portal_aktiv and (wechsel or not war_aktiv):
        # Frisch verbunden: Die erste Übertragung beginnt mit einem leeren Portal. So bleibt
        # dort nichts liegen, was steuy nicht kennt (alter Stand, fremde Einträge).
        merke_leeren()
    if geaendert:
        protokolliere(
            "kundenportal_einstellungen", nutzer_id=nutzer_id, details={"felder": geaendert}
        )
    db.session.commit()
    return geaendert


# Was steuy im Portal ablegt. Die übrigen Einträge in PortalStand sind Merker.
INHALT = ("firma", "logo", "kunde", "beleg", "datei", "link")


def _liegt_etwas_im_portal() -> bool:
    return (
        db.session.execute(
            select(PortalStand.art).where(PortalStand.art.in_((*INHALT, "leeren"))).limit(1)
        ).first()
        is not None
    )


def merke_leeren() -> None:
    """Vor der nächsten Übertragung das Portal leeren (ohne Commit)."""
    if db.session.get(PortalStand, ("leeren", "1")) is None:
        db.session.add(PortalStand(art="leeren", kennung="1", pruefsumme="-"))


def vergiss_stand(gewerbe: Gewerbe, ereignisse: bool = False, von_hand: bool = False) -> None:
    """Beim nächsten Abgleich alles neu übertragen. Die Einträge bleiben dabei stehen, nur ihre
    Prüfsumme gilt als veraltet: steuy vergisst nie, was es ins Portal gelegt hat, sonst
    bliebe dort liegen, was inzwischen zurückgezogen ist (ein gesperrter Link).
    Mit `ereignisse` auch die Ereignisse von vorn lesen: nur, wenn das Portal ein anderes oder
    ein leeres ist. Sonst kämen Meldungen der Kunden ein zweites Mal an.
    `von_hand` („Alles neu übertragen“ in den Einstellungen) hebt außerdem die Bremse auf, die
    ein Portal bekommt, das immer wieder eine neue Installation meldet."""
    db.session.execute(update(PortalStand).where(PortalStand.art.in_(INHALT)).values(pruefsumme=""))
    if von_hand:
        db.session.execute(delete(PortalStand).where(PortalStand.art.in_(("instanz", "wechsel"))))
    if ereignisse:
        gewerbe.portal_ereignis_nr = 0


def leeren_steht_aus() -> bool:
    return db.session.get(PortalStand, ("leeren", "1")) is not None


def leere_portal() -> bool:
    """Alles, was steuy ins Portal gelegt hat, dort löschen (Belege, Kunden, Konten, Links).
    Gibt zurück, ob es geklappt hat. Erst dann vergisst steuy, was dort lag."""
    try:
        with frist(15):
            ruf("DELETE", "/sync/v1/alles")
    except PortalFehler as fehler:
        db.session.rollback()
        current_app.logger.warning("Kundenportal nicht geleert: %s", fehler)
        return False
    db.session.execute(delete(PortalStand).where(PortalStand.art.in_((*INHALT, "leeren"))))
    db.session.commit()
    return True


def _leere_wenn_noetig() -> None:
    """Steht ein Leeren aus (frisch verbunden, Portal neu aufgesetzt oder zurückgespielt),
    geschieht es jetzt, vor jeder Übertragung. Scheitert es, wird nichts übertragen."""
    if not leeren_steht_aus():
        return
    try:
        ruf("DELETE", "/sync/v1/alles")
    except PortalFehler as fehler:
        raise PortalFehler(
            "steuy muss das Kundenportal erst leeren, bevor es wieder etwas überträgt, und "
            f"das hat nicht geklappt. ({fehler}) Läuft dort eine ältere Version des Portals? "
            "Dann bitte das Portal aktualisieren."
        ) from fehler
    db.session.execute(delete(PortalStand).where(PortalStand.art.in_((*INHALT, "leeren"))))
    db.session.commit()


@contextlib.contextmanager
def allein(warten: float = 0.0):
    """Sorgt dafür, dass nur ein Abgleich zur selben Zeit überträgt oder Ereignisse verarbeitet
    (Dauerlauf, Knopf in den Einstellungen, Versand einer Mail). Liefert, ob die Sperre frei
    war. Die Sperre hängt an einer eigenen Verbindung zur Datenbank, nicht an der Transaktion."""
    with db.engine.connect() as verbindung:
        ende = time.monotonic() + warten
        while True:
            frei = verbindung.execute(
                text("SELECT pg_try_advisory_lock(:k)"), {"k": SPERRE}
            ).scalar()
            if frei or time.monotonic() >= ende:
                break
            time.sleep(0.2)
        verbindung.commit()
        try:
            yield bool(frei)
        finally:
            if frei:
                verbindung.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": SPERRE})
                verbindung.commit()


# ---------- Was übertragen wird ----------


def _summe(daten) -> str:
    kanonisch = json.dumps(daten, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(kanonisch.encode()).hexdigest()


def email_eindeutig(kontakt: Kontakt) -> bool:
    """Im Portal meldet man sich mit der E-Mail-Adresse an. Steht dieselbe Adresse bei zwei
    Kunden, wäre nicht klar, wessen Konto gemeint ist: Dann gibt es für keinen ein Konto."""
    adresse = (kontakt.email or "").strip().lower()
    if not adresse:
        return False
    gleiche = db.session.scalar(
        select(func.count())
        .select_from(Kontakt)
        .where(
            func.lower(func.trim(Kontakt.email)) == adresse,
            Kontakt.kundennummer.is_not(None),
            Kontakt.archiviert.is_(False),
        )
    )
    return gleiche == 1


def konto_erlaubt(kontakt: Kontakt, gewerbe: Gewerbe) -> bool:
    from app.services import mail

    return bool(
        gewerbe.portal_konten
        and mail.eingerichtet()  # ohne Mailversand käme kein Code an
        and kontakt.ist_kunde
        and kontakt.kundennummer
        and not kontakt.portal_konto_gesperrt
        and not kontakt.archiviert
        and email_eindeutig(kontakt)
    )


def hat_konto(kontakt: Kontakt, gewerbe: Gewerbe) -> bool:
    """Der Kunde hat ein Kundenkonto und darf es gerade auch haben. Ob es ein Konto gibt,
    entscheidet allein steuy: Es entsteht nur über einen Code, den steuy selbst verschickt und
    geprüft hat. Das Portal richtet sich danach."""
    return kontakt.portal_konto_seit is not None and konto_erlaubt(kontakt, gewerbe)


def freigegebene_belege() -> list[Rechnung]:
    """Belege, die Kunden sehen dürfen: festgeschrieben und entweder mit aktivem Kundenlink
    (wurde verschickt) oder von einem Kunden mit Kundenkonto."""
    gewerbe = aktuelles_gewerbe()
    mit_link = exists().where(
        Kundenlink.rechnung_id == Rechnung.id, Kundenlink.gesperrt_am.is_(None)
    )
    mit_konto = exists().where(
        Kontakt.id == Rechnung.kontakt_id, Kontakt.portal_konto_seit.is_not(None)
    )
    kandidaten = db.session.execute(
        select(Rechnung, mit_link.label("mit_link"))
        .where(
            Rechnung.belegart.in_(kundenportal.PORTAL_BELEGARTEN),
            Rechnung.finalisiert_am.is_not(None),
            or_(mit_link, mit_konto),
        )
        .order_by(Rechnung.id)
    ).all()
    konto: dict[int, bool] = {}
    belege = []
    for rechnung, verschickt in kandidaten:
        if not verschickt:
            # Nur über das Konto sichtbar: Das Konto muss gerade erlaubt sein
            if rechnung.kontakt_id not in konto:
                kontakt = db.session.get(Kontakt, rechnung.kontakt_id)
                konto[rechnung.kontakt_id] = kontakt is not None and hat_konto(kontakt, gewerbe)
            if not konto[rechnung.kontakt_id]:
                continue
        belege.append(rechnung)
    return belege


def standard_datenschutz(gewerbe: Gewerbe) -> str:
    """Beschreibt, was das Portal technisch tut. Kein Rechtstext: Wer mehr braucht, trägt in
    den Einstellungen seinen eigenen ein."""
    return (
        f"Dieses Kundenportal betreibt {gewerbe.name} (Anschrift im Impressum).\n\n"
        "Was hier verarbeitet wird: die Belege, die wir für Sie bereitstellen (Rechnungen, "
        "Angebote, Lieferscheine, Zahlungserinnerungen), Ihr Name, Ihre Postleitzahl und, wenn "
        "Sie ein Kundenkonto haben, Ihre E-Mail-Adresse. Nehmen Sie ein Angebot an oder lehnen "
        "es ab, melden Sie eine Zahlung oder stellen Sie eine Anfrage, speichern wir Ihre "
        "Angaben dazu, den Zeitpunkt und die Internetadresse (IP), von der sie kamen.\n\n"
        "Cookies: Das Portal setzt nur Cookies, die es für seine Funktion braucht (Anmeldung, "
        "Schutz der Formulare, Wiedererkennen Ihres Browsers bei der Anmeldung). Es gibt keine "
        "Werbung, keine Auswertung Ihres Verhaltens und keine eingebundenen fremden Dienste.\n\n"
        "Zum Schutz vor Missbrauch werden Zugriffe protokolliert und Fehlversuche gezählt.\n\n"
        "Fragen zum Datenschutz und zu Ihren Rechten (Auskunft, Berichtigung, Löschung) "
        f"richten Sie bitte an {gewerbe.email}."
    )


def firma_stand(gewerbe: Gewerbe) -> dict:
    return {
        "name": gewerbe.name,
        "inhaber": gewerbe.inhaber,
        "strasse": gewerbe.strasse,
        "plz": gewerbe.plz,
        "ort": gewerbe.ort,
        "email": gewerbe.email,
        "telefon": gewerbe.telefon or "",
        "iban": gewerbe.iban or "",
        "bic": gewerbe.bic or "",
        "bank": gewerbe.bank or "",
        "kontoinhaber": gewerbe.kontoinhaber or "",
        "impressum": "\n".join(
            z
            for z in (
                gewerbe.name,
                gewerbe.inhaber if gewerbe.inhaber != gewerbe.name else "",
                gewerbe.strasse,
                f"{gewerbe.plz} {gewerbe.ort}",
                f"E-Mail: {gewerbe.email}",
                f"Telefon: {gewerbe.telefon}" if gewerbe.telefon else "",
                f"USt-IdNr.: {gewerbe.ust_idnr}" if gewerbe.ust_idnr else "",
            )
            if z
        ),
        "datenschutz": (gewerbe.portal_datenschutz or standard_datenschutz(gewerbe))[:20000],
        "konten_erlaubt": bool(gewerbe.portal_konten),
        "anfragen_erlaubt": bool(gewerbe.portal_anfragen),
        "plz_abfrage": bool(gewerbe.kundenportal_plz),
    }


def kunde_stand(kontakt: Kontakt, gewerbe: Gewerbe) -> dict:
    return {
        "name": kontakt.briefname,
        "email": (kontakt.email or "").strip().lower(),
        "plz": kontakt.plz or "",
        "konto_erlaubt": konto_erlaubt(kontakt, gewerbe),
        # Ob es ein Konto gibt, sagt steuy. Das Portal legt es danach an oder entfernt es.
        "konto": hat_konto(kontakt, gewerbe),
    }


def _kundennummer(rechnung: Rechnung) -> int | None:
    kontakt = db.session.get(Kontakt, rechnung.kontakt_id) if rechnung.kontakt_id else None
    return kontakt.kundennummer if kontakt and kontakt.ist_kunde else None


def beleg_stand(r: Rechnung) -> dict:
    from app.web.filter import prozent

    offen = r.offen_cent if r.ist_rechnung else 0
    return {
        "art": r.belegart,
        "nummer": r.nummer,
        "titel": r.titel,
        "kundennummer": _kundennummer(r),
        "datum": r.rechnungsdatum.isoformat(),
        "faellig_am": r.faellig_am.isoformat() if r.faellig_am else None,
        "gueltig_bis": r.gueltig_bis.isoformat() if r.gueltig_bis else None,
        "summe_cent": r.summe_cent,
        "offen_cent": offen,
        "zu_zahlen_cent": kundenportal.zu_zahlen_cent(r) if r.ist_rechnung else 0,
        "status": r.status,
        "empfaenger_name": r.empfaenger_name or "",
        "empfaenger_plz": r.empfaenger_plz or "",
        "verwendungszweck": r.nummer,
        "hinweis": (r.hinweis_steuerbefreiung or "")[:600],
        "bezug": r.bezug.nummer if r.belegart == "korrektur" and r.bezug else "",
        "unterschrift_verlangt": bool(r.unterschrift_verlangt),
        "zahlungsmeldung": _meldungsstand(r) if r.ist_rechnung else "",
        "pdf_sha256": r.pdf_sha256,
        "positionen": [
            {
                "typ": p.typ,
                "bezeichnung": p.bezeichnung,
                "beschreibung": (p.beschreibung or "")[:1000],
                "menge": menge_als_text(p.menge_tausendstel),
                "einheit": p.einheit or "",
                "einzelpreis_cent": p.einzelpreis_cent,
                "rabatt": f"{prozent(p.rabatt_bp)} %" if p.rabatt_bp else "",
                "betrag_cent": p.betrag_cent,
            }
            for p in r.positionen
        ],
        "zahlungen": [
            {"datum": z.datum.isoformat(), "betrag_cent": z.betrag_cent}
            for z in r.zahlungen
            if z.storno_von_id is None and not _storniert(z, r)
        ]
        if r.ist_rechnung
        else [],
        "mahnungen": [
            {"nr": m.id, "bezeichnung": m.bezeichnung, "datum": m.datum.isoformat()}
            for m in kundenportal.mahnungen(r)
        ],
    }


def _meldungsstand(rechnung: Rechnung) -> str:
    """Stand der letzten Zahlungsmeldung des Kunden: offen, bestaetigt, verworfen oder leer."""
    letzte = db.session.execute(
        select(Zahlungsmeldung.status)
        .where(Zahlungsmeldung.rechnung_id == rechnung.id)
        .order_by(Zahlungsmeldung.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    return letzte or ""


def _storniert(zahlung, rechnung: Rechnung) -> bool:
    return any(z.storno_von_id == zahlung.id for z in rechnung.zahlungen)


def _dateien(r: Rechnung) -> dict[str, tuple[str, str, str]]:
    """Dateiart → (Prüfsumme in der Ablage, Name, Typ)."""
    from app.services.versand import dateiname

    dateien = {}
    if r.pdf_sha256:
        dateien["pdf"] = (r.pdf_sha256, dateiname(r), "application/pdf")
    if r.xml_sha256:
        dateien["xml"] = (r.xml_sha256, f"{r.nummer}.xml", "application/xml")
    for m in kundenportal.mahnungen(r):
        dateien[f"mahnung-{m.id}"] = (m.pdf_sha256, dateiname(r, m), "application/pdf")
    return dateien


def portal_schluesselhash(schluessel: str) -> str:
    """So kennt das Portal einen Kundenlink: als Prüfsumme, nie im Klartext."""
    return hashlib.sha256(("kundenlink\x00" + schluessel).encode()).hexdigest()


@dataclass
class Ergebnis:
    uebertragen: int = 0
    entfernt: int = 0
    ereignisse: int = 0
    probleme: list[str] = field(default_factory=list)

    def text(self) -> str:
        teile = [f"{self.uebertragen} übertragen"]
        if self.entfernt:
            teile.append(f"{self.entfernt} zurückgezogen")
        if self.ereignisse:
            teile.append(f"{self.ereignisse} Ereignisse verarbeitet")
        if self.probleme:
            teile.append(f"{len(self.probleme)} Probleme")
        return ", ".join(teile)


class _Abgleich:
    """Ein Durchlauf: vergleicht den Soll-Stand mit dem zuletzt übertragenen."""

    def __init__(self, ergebnis: Ergebnis) -> None:
        self.ergebnis = ergebnis
        self.bekannt = {
            (s.art, s.kennung): s for s in db.session.execute(select(PortalStand)).scalars()
        }
        self.gesehen: set[tuple[str, str]] = set()

    def setze(self, art: str, kennung: str, pruefsumme: str, senden, name: str = "") -> bool:
        """Überträgt, wenn die Prüfsumme neu ist. `senden` macht den eigentlichen Aufruf. Nimmt
        das Portal genau diesen Eintrag nicht an (zu groß, zu viele Positionen) oder fehlt die
        Datei in der Ablage, geht der Lauf weiter: Der Eintrag steht unter den Problemen und
        wird später wieder versucht (oder sobald er sich geändert hat). Gibt zurück, ob der
        Eintrag im Portal jetzt auf diesem Stand ist."""
        self.gesehen.add((art, kennung))
        eintrag = self.bekannt.get((art, kennung))
        if eintrag is not None and eintrag.pruefsumme == pruefsumme:
            return True
        if eintrag is not None and eintrag.pruefsumme[:1] in WARTEN:
            selbe = eintrag.pruefsumme[1:] == pruefsumme[:63]
            alter = datetime.now(UTC) - eintrag.uebertragen_am
            if selbe and alter < WARTEN[eintrag.pruefsumme[0]]:
                self.ergebnis.probleme.append(f"{name or art}: vom Kundenportal nicht angenommen")
                return False
        # Zwischendurch ausgeschaltet (in den Einstellungen, von einem anderen Vorgang)? Dann
        # sofort aufhören: Danach wird das Portal geleert. Frisch aus der Datenbank gelesen,
        # nicht aus dem, was diese Sitzung schon geladen hat.
        if not db.session.scalar(select(Gewerbe.portal_aktiv).where(Gewerbe.id == 1)):
            raise PortalFehler("Das Kundenportal wurde ausgeschaltet.")
        if eintrag is None:
            # Vor dem Senden vormerken: Kommt der Aufruf an, die Antwort aber nicht, weiß steuy
            # trotzdem, dass dort etwas liegen kann, und zieht es notfalls wieder zurück
            eintrag = PortalStand(art=art, kennung=kennung, pruefsumme="")
            db.session.add(eintrag)
            self.bekannt[(art, kennung)] = eintrag
            db.session.commit()
        marke = None
        try:
            senden()
        except PortalAblehnung as fehler:
            marke = ZU_GROSS if fehler.status == 413 else ABGELEHNT
            self.ergebnis.probleme.append(f"{name or art}: {fehler}")
        except (ablage.AblageBeschaedigt, OSError, ValueError):
            marke = ABGELEHNT
            self.ergebnis.probleme.append(f"{name or art}: Datei fehlt oder ist nicht lesbar")
        eintrag.pruefsumme = pruefsumme if marke is None else marke + pruefsumme[:63]
        eintrag.uebertragen_am = datetime.now(UTC)
        db.session.commit()
        if marke is None:
            self.ergebnis.uebertragen += 1
        return marke is None

    def im_portal(self, art: str, kennung: str) -> bool:
        eintrag = self.bekannt.get((art, kennung))
        return eintrag is not None and eintrag.pruefsumme[:1] not in WARTEN

    def raeume_auf(self, art: str, pfad) -> None:
        """Was nicht mehr freigegeben ist, im Portal zurückziehen. Als zurückgezogen gilt ein
        Eintrag nur, wenn das Portal das Löschen bestätigt hat: Sonst bleibt er vorgemerkt und
        wird beim nächsten Lauf wieder versucht."""
        for (a, kennung), eintrag in list(self.bekannt.items()):
            if a != art or (a, kennung) in self.gesehen:
                continue
            ziel = pfad(kennung)
            if ziel:
                try:
                    ruf("DELETE", ziel)
                except PortalAblehnung as fehler:
                    self.ergebnis.probleme.append(f"{art} {kennung} nicht zurückgezogen: {fehler}")
                    continue
            db.session.delete(eintrag)
            db.session.commit()
            del self.bekannt[(a, kennung)]
            self.ergebnis.entfernt += 1


def _kunde(lauf: _Abgleich, kontakt: Kontakt, gewerbe: Gewerbe) -> bool:
    stand = kunde_stand(kontakt, gewerbe)
    nummer = kontakt.kundennummer
    return lauf.setze(
        "kunde",
        str(nummer),
        _summe(stand),
        lambda: ruf("PUT", f"/sync/v1/kunden/{nummer}", stand),
        name=f"Kunde {nummer}",
    )


def melde_kunde(kontakt: Kontakt) -> None:
    """Den Stand eines Kunden sofort ins Portal bringen (z. B. ein eben bestätigtes Konto)."""
    if not leeren_steht_aus():
        _kunde(_Abgleich(Ergebnis()), kontakt, aktuelles_gewerbe())


def uebertrage(ergebnis: Ergebnis | None = None) -> Ergebnis:
    """Bringt das Portal auf den Stand von steuy. Überträgt nur Geändertes. Ein einzelner
    Eintrag, den das Portal nicht annimmt, hält die anderen und das Zurückziehen nicht auf."""
    ergebnis = ergebnis or Ergebnis()
    gewerbe = aktuelles_gewerbe()
    _leere_wenn_noetig()
    lauf = _Abgleich(ergebnis)

    firma = firma_stand(gewerbe)
    lauf.setze("firma", "1", _summe(firma), lambda: ruf("PUT", "/sync/v1/firma", firma), "Firma")
    _logo(lauf)

    belege = freigegebene_belege()
    kontakte = {}
    for r in belege:
        kontakt = db.session.get(Kontakt, r.kontakt_id) if r.kontakt_id else None
        if kontakt is not None and kontakt.ist_kunde and kontakt.kundennummer:
            kontakte[kontakt.kundennummer] = kontakt
    # Zuerst zurückziehen, was nicht mehr hinübergehört (gesperrte Links zuerst): Das soll nie
    # hinter einer langen Übertragung warten
    gilt = set()
    for r in belege:
        gilt.add(("beleg", str(r.id)))
        gilt.update(("datei", f"{r.id}:{art}") for art in _dateien(r))
        link = kundenportal.aktueller_link(r)
        if link is not None:
            gilt.add(("link", str(link.id)))
    gilt.update(("kunde", str(nummer)) for nummer in kontakte)
    lauf.gesehen |= gilt
    lauf.raeume_auf("link", lambda k: f"/sync/v1/links/{k}")
    lauf.raeume_auf("datei", lambda k: "/sync/v1/belege/{}/dateien/{}".format(*k.split(":", 1)))
    lauf.raeume_auf("beleg", lambda k: f"/sync/v1/belege/{k}")
    lauf.raeume_auf("kunde", lambda k: f"/sync/v1/kunden/{k}")

    for _nummer, kontakt in sorted(kontakte.items()):
        _kunde(lauf, kontakt, gewerbe)
    for r in belege:
        _beleg(lauf, r)
    return ergebnis


def schiebe_beleg(rechnung: Rechnung) -> bool:
    """Einen Beleg sofort ins Portal bringen, z. B. direkt vor dem Versand der E-Mail: Der Link
    darin soll schon funktionieren, wenn die Mail ankommt. Das darf den Versand nie aufhalten
    oder verhindern: höchstens ein paar Sekunden, und jeder Fehler endet hier. Klappt es nicht,
    holt der Abgleich im Hintergrund es nach. Gibt zurück, ob es geklappt hat."""
    global _pause_bis
    try:
        gewerbe = aktuelles_gewerbe()
        if not verbunden(gewerbe) or rechnung.ist_entwurf:
            return False
        if time.monotonic() < _pause_bis:
            return False  # eben erst gescheitert: nicht jede weitere Mail warten lassen
        if leeren_steht_aus():
            return False  # erst leert der Abgleich das Portal, dann füllt er es
        with frist(8), allein(1) as frei:
            if not frei:
                # Der Dauerlauf überträgt gerade, der Beleg kommt mit. Die nächsten Mails
                # warten darauf nicht noch einmal.
                _pause_bis = time.monotonic() + 20
                return False
            lauf = _Abgleich(Ergebnis())
            firma = firma_stand(gewerbe)
            lauf.setze("firma", "1", _summe(firma), lambda: ruf("PUT", "/sync/v1/firma", firma))
            kontakt = db.session.get(Kontakt, rechnung.kontakt_id) if rechnung.kontakt_id else None
            if kontakt is not None and kontakt.ist_kunde and kontakt.kundennummer:
                _kunde(lauf, kontakt, gewerbe)
            return _beleg(lauf, rechnung)
    except Exception as fehler:  # noqa: BLE001 - der Versand der Mail geht vor
        db.session.rollback()
        _pause_bis = time.monotonic() + 60
        current_app.logger.warning(
            "Beleg %s noch nicht im Kundenportal: %s", rechnung.id, type(fehler).__name__
        )
        return False


def ersetze_link(rechnung: Rechnung, alter_link_id: int | None) -> bool:
    """Ein Kundenlink wurde gesperrt und neu erzeugt: den alten im Portal sofort entfernen und
    den neuen hinüberbringen. Gibt zurück, ob beides geklappt hat. Klappt das Entfernen nicht,
    bleibt der alte Link vorgemerkt: Der Abgleich zieht ihn zurück, sobald das Portal wieder
    erreichbar ist."""
    if not verbunden():
        return True
    entfernt = alter_link_id is None
    if alter_link_id is not None:
        kennung = str(alter_link_id)
        try:
            # Vormerken, falls steuy von diesem Link im Portal noch nichts wusste (die Antwort
            # auf seine Übertragung kann verloren gegangen sein)
            if db.session.get(PortalStand, ("link", kennung)) is None:
                db.session.add(PortalStand(art="link", kennung=kennung, pruefsumme=""))
                db.session.commit()
            if not leeren_steht_aus():
                with frist(8):
                    ruf("DELETE", f"/sync/v1/links/{kennung}")
                # Nur nach der Bestätigung des Portals gilt der Link als entfernt
                db.session.execute(
                    delete(PortalStand).where(
                        PortalStand.art == "link", PortalStand.kennung == kennung
                    )
                )
                db.session.commit()
                entfernt = True
        except Exception as fehler:  # noqa: BLE001 - die Seite in steuy geht vor
            db.session.rollback()
            current_app.logger.warning("Alter Kundenlink noch im Portal: %s", type(fehler).__name__)
    return schiebe_beleg(rechnung) and entfernt


def _logo(lauf: _Abgleich) -> None:
    from app.services.drucklayout import _zeile

    zeile = _zeile()
    if zeile.logo_sha256:
        lauf.setze(
            "logo",
            "1",
            zeile.logo_sha256,
            lambda: ruf(
                "PUT",
                "/sync/v1/firma/logo",
                **_logo_klein(ablage.lies(zeile.logo_sha256)),
            ),
            name="Logo",
        )
    else:
        lauf.raeume_auf("logo", lambda _k: "/sync/v1/firma/logo")


def _logo_klein(inhalt: bytes) -> dict:
    """Das Logo fürs Portal: höchstens 1600 Pixel Kantenlänge, ohne Beigaben. Für den Druck
    darf es in steuy größer sein, als das Portal annimmt."""
    import io

    from PIL import Image

    with Image.open(io.BytesIO(inhalt)) as bild:
        png = bild.format != "JPEG"
        bild.load()
        bild.info.clear()
        bild.thumbnail((1600, 1600))
        puffer = io.BytesIO()
        if png:
            if bild.mode not in ("RGB", "RGBA", "L", "LA", "P"):
                bild = bild.convert("RGBA")
            bild.save(puffer, format="PNG", optimize=True)
        else:
            bild.convert("RGB").save(puffer, format="JPEG", quality=88)
    return {"roh": puffer.getvalue(), "typ": "image/png" if png else "image/jpeg"}


def _beleg(lauf: _Abgleich, r: Rechnung) -> bool:
    stand = beleg_stand(r)
    nummer = stand["kundennummer"]
    if nummer is not None and not lauf.im_portal("kunde", str(nummer)):
        # Ohne den Kunden nähme das Portal den Beleg nicht an. Nicht als abgelehnt merken:
        # Sobald der Kunde drüben ist, geht auch der Beleg.
        lauf.gesehen.add(("beleg", str(r.id)))
        lauf.ergebnis.probleme.append(f"{r.nummer}: Kunde {nummer} ist noch nicht im Portal")
        return False
    if not lauf.setze(
        "beleg",
        str(r.id),
        _summe(stand),
        lambda: ruf("PUT", f"/sync/v1/belege/{r.id}", stand),
        name=r.nummer,
    ):
        return False  # ohne den Beleg nimmt das Portal auch Dateien und Link nicht
    ok = True
    for art, (pruefsumme, name, typ) in _dateien(r).items():
        ok &= lauf.setze(
            "datei",
            f"{r.id}:{art}",
            pruefsumme,
            lambda art=art, pruefsumme=pruefsumme, name=name, typ=typ: ruf(
                "PUT",
                f"/sync/v1/belege/{r.id}/dateien/{art}",
                roh=ablage.lies(pruefsumme),
                typ=typ,
                kopf={"X-Steuy-Name": name.encode("ascii", "ignore").decode()},
                zeitlimit=120,
            ),
            name=f"{r.nummer} ({art})",
        )
    link = kundenportal.aktueller_link(r)
    schluessel = entschluessele(link.schluessel_geheim) if link else None
    if link is not None and schluessel:
        daten = {"schluessel_hash": portal_schluesselhash(schluessel), "beleg_id": r.id}
        ok &= lauf.setze(
            "link",
            str(link.id),
            _summe(daten),
            lambda: ruf("PUT", f"/sync/v1/links/{link.id}", daten),
            name=f"{r.nummer} (Link)",
        )
    return ok


# ---------- Was in steuy auf eine Entscheidung wartet ----------


def offene_meldungen() -> list[Zahlungsmeldung]:
    return list(
        db.session.execute(
            select(Zahlungsmeldung)
            .where(Zahlungsmeldung.status == "offen")
            .order_by(Zahlungsmeldung.gemeldet_am)
        ).scalars()
    )


def meldung_zu(rechnung: Rechnung) -> Zahlungsmeldung | None:
    return db.session.execute(
        select(Zahlungsmeldung)
        .where(Zahlungsmeldung.rechnung_id == rechnung.id, Zahlungsmeldung.status == "offen")
        .limit(1)
    ).scalar_one_or_none()


def bestaetige_meldungen(rechnung: Rechnung, nutzer_id: int | None) -> None:
    """Eine Zahlung ist erfasst: Die Meldung des Kunden ist damit erledigt (ohne Commit)."""
    for meldung in db.session.execute(
        select(Zahlungsmeldung).where(
            Zahlungsmeldung.rechnung_id == rechnung.id, Zahlungsmeldung.status == "offen"
        )
    ).scalars():
        meldung.status = "bestaetigt"
        meldung.erledigt_am = datetime.now(UTC)
        meldung.erledigt_von = nutzer_id


def verwirf_meldung(meldung: Zahlungsmeldung, nutzer_id: int) -> None:
    """Das Geld ist nicht angekommen. Der Kunde sieht im Portal einen Hinweis und kann erneut
    melden."""
    if meldung.status != "offen":
        raise PortalFehler("Diese Meldung ist schon erledigt.")
    meldung.status = "verworfen"
    meldung.erledigt_am = datetime.now(UTC)
    meldung.erledigt_von = nutzer_id
    protokolliere(
        "zahlungsmeldung_verworfen",
        nutzer_id=nutzer_id,
        objekt_typ="rechnung",
        objekt_id=meldung.rechnung_id,
    )
    db.session.commit()


def anfragen(nur_neue: bool = False) -> list[Kundenanfrage]:
    abfrage = select(Kundenanfrage).order_by(Kundenanfrage.eingegangen_am.desc())
    if nur_neue:
        abfrage = abfrage.where(Kundenanfrage.status == "neu")
    return list(db.session.execute(abfrage.limit(200)).scalars())


def erledige_anfrage(anfrage: Kundenanfrage, nutzer_id: int, erledigt: bool = True) -> None:
    anfrage.status = "erledigt" if erledigt else "neu"
    anfrage.erledigt_am = datetime.now(UTC) if erledigt else None
    anfrage.erledigt_von = nutzer_id if erledigt else None
    db.session.commit()


def sperre_konto(kontakt: Kontakt, gesperrt: bool, nutzer_id: int) -> None:
    """Kundenkonto für diesen Kunden sperren oder wieder erlauben. Beim nächsten Abgleich
    erfährt es das Portal: Ein gesperrter Kunde bekommt keinen Code mehr."""
    kontakt.portal_konto_gesperrt = gesperrt
    if gesperrt:
        kontakt.portal_konto_seit = None
        db.session.execute(delete(PortalCode).where(PortalCode.kontakt_id == kontakt.id))
    protokolliere(
        "kundenkonto_gesperrt" if gesperrt else "kundenkonto_erlaubt",
        nutzer_id=nutzer_id,
        objekt_typ="kontakt",
        objekt_id=kontakt.id,
    )
    db.session.commit()


# ---------- Ein ganzer Durchlauf und der Dauerlauf ----------


def raeume_meldungen() -> None:
    """Zahlungsmeldungen zu Rechnungen, die inzwischen nicht mehr offen sind (auf anderem Weg
    bezahlt, storniert): erledigt, ohne dass jemand klicken muss."""
    for meldung in offene_meldungen():
        status = meldung.rechnung.status
        if status in ("offen", "teilbezahlt"):
            continue
        meldung.status = "bestaetigt" if status == "bezahlt" else "verworfen"
        meldung.erledigt_am = datetime.now(UTC)
    db.session.commit()


def _merke_lauf(ergebnis: Ergebnis | None, fehler: str | None) -> None:
    """Zeitpunkt und Fehler für die Einstellungen. Geschrieben wird nur, wenn sich etwas
    geändert hat oder alle paar Minuten: Sonst sähe die Änderungserkennung des Dauerlaufs
    jeden Lauf als Änderung."""
    gewerbe = aktuelles_gewerbe()
    jetzt = datetime.now(UTC)
    meldung = fehler or (ergebnis.probleme[0] if ergebnis and ergebnis.probleme else None)
    meldung = meldung[:300] if meldung else None
    if gewerbe.portal_fehler != meldung and gewerbe.portal_aktiv:
        gewerbe.portal_fehler = meldung
    geschehen = ergebnis is not None and (ergebnis.uebertragen or ergebnis.entfernt)
    alt = gewerbe.portal_abgleich_am
    if fehler is None and (geschehen or alt is None or jetzt - alt > timedelta(minutes=5)):
        gewerbe.portal_abgleich_am = jetzt
    db.session.commit()


def gleiche_ab(warten: int = 0, voll: bool = True) -> Ergebnis:
    """Erst hinschieben, dann abholen. Merkt sich Zeitpunkt und Fehler für die Einstellungen.
    Ohne `voll` wird nur abgeholt (der Dauerlauf weiß, dass sich in steuy nichts geändert hat)."""
    ergebnis = Ergebnis()
    try:
        if voll:
            if leeren_steht_aus() and (aktuelles_gewerbe().portal_ereignis_nr or 0) > 0:
                # Dasselbe Portal wird gleich geleert: vorher abholen, was Kunden dort getan
                # haben, sonst ginge es verloren. Scheitert das, wird trotzdem geleert.
                with contextlib.suppress(PortalFehler):
                    hole_ereignisse(0, ergebnis)
            with allein() as frei:
                if not frei:
                    raise PortalBeschaeftigt("Ein Abgleich läuft gerade schon.")
                raeume_meldungen()
                uebertrage(ergebnis)
        hole_ereignisse(warten, ergebnis)
    except PortalBeschaeftigt:
        raise
    except PortalFehler as fehler:
        db.session.rollback()
        _merke_lauf(None, str(fehler))
        raise
    _merke_lauf(ergebnis, None)
    return ergebnis


BEOBACHTET = (
    "gewerbe", "kontakt", "rechnung", "rechnungsposition", "zahlung", "mahnung", "kundenlink",
    "zahlungsmeldung", "drucklayout",
)  # fmt: skip


def _aenderungsstand() -> int | None:
    """Eine Zahl, die sich ändert, sobald in einer der Tabellen etwas geschrieben wurde, aus
    denen der Stand fürs Portal entsteht (Zähler der Datenbank). So muss der Dauerlauf nicht
    alle paar Sekunden jeden Beleg neu vergleichen. None, wenn die Zähler nicht lesbar sind:
    Dann wird immer verglichen."""
    try:
        return db.session.execute(
            text(
                "SELECT coalesce(sum(n_tup_ins + n_tup_upd + n_tup_del), 0) "
                "FROM pg_stat_user_tables WHERE relname = ANY(:tabellen)"
            ),
            {"tabellen": list(BEOBACHTET)},
        ).scalar()
    except Exception:  # noqa: BLE001 - nur eine Abkürzung, nie ein Grund zu scheitern
        db.session.rollback()
        return None


def dienst(pause: float = 3.0, warten: int = 20, voll_alle: float = 600.0) -> None:
    """Dauerlauf im Zeitplan-Container: hinschieben, dann bis zu `warten` Sekunden auf
    Ereignisse warten. So kommen Kundenaktionen nach Sekunden an, obwohl nur steuy anruft.
    Verglichen wird, wenn sich in steuy etwas geändert hat, und sicherheitshalber alle zehn
    Minuten."""
    fehler_in_folge = 0
    gesehen, zuletzt_voll = None, 0.0
    while True:
        try:
            if verbunden():
                stand = _aenderungsstand()
                faellig = time.monotonic() - zuletzt_voll >= voll_alle
                voll = stand is None or stand != gesehen or faellig or bool(fehler_in_folge)
                ergebnis = gleiche_ab(warten, voll=voll)
                if voll:
                    # Den Stand erst jetzt festhalten: Der Lauf selbst schreibt auch
                    gesehen, zuletzt_voll = _aenderungsstand(), time.monotonic()
                if ergebnis.ereignisse:
                    gesehen = None  # Kunden haben etwas getan: gleich neu vergleichen
                fehler_in_folge = 0
                time.sleep(pause)
            else:
                db.session.rollback()
                time.sleep(30)
        except PortalBeschaeftigt:
            time.sleep(2)
        except PortalFehler as fehler:
            fehler_in_folge += 1
            if fehler_in_folge in (1, 10) or fehler_in_folge % 100 == 0:
                current_app.logger.warning("Kundenportal: %s", fehler)
            time.sleep(min(30 * fehler_in_folge, 300))
        except Exception:  # noqa: BLE001 - der Dauerlauf darf nie enden
            db.session.rollback()
            current_app.logger.exception("Kundenportal: Fehler im Abgleich")
            time.sleep(60)
        finally:
            db.session.remove()
