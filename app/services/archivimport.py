"""Belegarchiv aus Lexware (DATEV-Format) übernehmen: Kontakte, Belege und Buchungen.

Zahlungen stehen im Archiv nicht drin. Alle Buchungen kommen deshalb als offen herein; für die
EÜR zählt erst die Zahlung (Zuflussprinzip), die erfasst der Nutzer danach selbst.
"""

import io
import re
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy import func, select

from app.domain.csvimport import CsvUngueltig, lies
from app.domain.datev_archiv import (
    BEWIRTUNG_KATEGORIE,
    KATEGORIE_NACH_KONTO,
    ArchivUngueltig,
    Eintrag,
    bewirtung_prozent,
    ist_bewirtung,
    lies_archiv,
)
from app.domain.geld import GeldFormatFehler, cent_zu_euro, euro_zu_cent
from app.domain.lexware_belege import BelegExport
from app.domain.lexware_journal import (
    JournalUngueltig,
    JournalZahlung,
    lies_zahlungen,
    normalisiere_nummer,
)
from app.domain.zahlung import ZahlungUngueltig
from app.extensions import db
from app.models import Beleg, Buchung, Kategorie, Kontakt
from app.services.belege import BelegUngueltig, BelegVorhanden, lade_hoch
from app.services.buchungen import (
    Buchungsdaten,
    BuchungUngueltig,
    erfasse_zahlung,
    festschreiben,
    lege_entwurf_an,
    storniere,
)
from app.services.kontakte import _bereinige, _vergib_nummern
from app.services.protokoll import protokolliere


@dataclass
class Ergebnis:
    art: str = "archiv"
    festgeschrieben: int = 0
    entwuerfe: int = 0
    kontakte_neu: int = 0
    storniert: int = 0
    uebersprungen: list[str] = field(default_factory=list)
    gutschriften: list[str] = field(default_factory=list)
    probleme: list[str] = field(default_factory=list)
    entwurf_gruende: dict[str, int] = field(default_factory=dict)
    hinweise: list[str] = field(default_factory=list)

    @property
    def neu(self) -> int:
        return self.festgeschrieben + self.entwuerfe


def _bezeichnung(e: Eintrag) -> str:
    return f"{e.datum:%d.%m.%Y} {e.rechnungsnr or 'ohne Nummer'} ({e.partner or 'ohne Name'})"


def _kategorien() -> dict[str, Kategorie]:
    return {k.name: k for k in db.session.execute(select(Kategorie)).scalars()}


def _finde_kontakt(e: Eintrag) -> Kontakt | None:
    if not e.partner:
        return None
    name = e.partner.lower()
    treffer = db.session.execute(
        select(Kontakt).where(
            (func.lower(func.coalesce(Kontakt.firmenname, "")) == name)
            | (func.lower(func.coalesce(Kontakt.nachname, "")) == name)
        )
    ).scalars()
    return next(iter(treffer), None)


def _lege_kontakt_an(e: Eintrag) -> Kontakt:
    ist_kunde = e.art == "einnahme"
    daten = {
        "art": "firma",
        "firmenname": e.partner,
        "ort": e.ort,
        "ust_idnr": e.ust_idnr,
    }
    kontakt = Kontakt(**_bereinige(daten), ist_kunde=ist_kunde, ist_lieferant=not ist_kunde)
    spalte = Kontakt.kundennummer if ist_kunde else Kontakt.lieferantennummer
    if (
        e.partner_nr
        and not db.session.execute(select(spalte).where(spalte == e.partner_nr)).first()
    ):
        if ist_kunde:
            kontakt.kundennummer = e.partner_nr
        else:
            kontakt.lieferantennummer = e.partner_nr
    _vergib_nummern(kontakt)
    db.session.add(kontakt)
    db.session.flush()
    return kontakt


def _rolle_ergaenzen(kontakt: Kontakt, e: Eintrag) -> None:
    if e.art == "einnahme" and not kontakt.ist_kunde:
        kontakt.ist_kunde = True
    elif e.art == "ausgabe" and not kontakt.ist_lieferant:
        kontakt.ist_lieferant = True
    _vergib_nummern(kontakt)


def _anzahl_gebucht(e: Eintrag) -> int:
    abfrage = select(func.count(Buchung.id)).where(
        Buchung.art == e.art,
        Buchung.belegdatum == e.datum,
        Buchung.betrag_cent == e.gesamt_cent,
        Buchung.belegnummer.is_not_distinct_from(e.rechnungsnr),
        Buchung.partner.is_not_distinct_from(e.partner),
        Buchung.storno_von_id.is_(None),
    )
    return db.session.execute(abfrage).scalar_one()


def _buchung_zum_storno(e: Eintrag) -> tuple[Buchung | None, bool]:
    """Lexware bucht einen Storno mit derselben Rechnungsnummer und negativem Betrag.
    Gibt (offene Buchung, gab es schon eine stornierte) zurück."""
    kandidaten = db.session.execute(
        select(Buchung).where(
            Buchung.art == e.art,
            Buchung.belegnummer.is_not_distinct_from(e.rechnungsnr),
            Buchung.partner.is_not_distinct_from(e.partner),
            Buchung.betrag_cent == -e.gesamt_cent,
            Buchung.storno_von_id.is_(None),
        )
    ).scalars()
    offen, schon = None, False
    for b in kandidaten:
        if b.storniert:
            schon = True
        elif not b.ist_entwurf and offen is None:
            offen = b
    return offen, schon


def importiere_archiv(
    inhalt: bytes, nutzer_id: int, pruefen: bool = False, bekannt: set | None = None
) -> Ergebnis:
    """Mit pruefen=True wird nichts gespeichert, nur gezählt (Vorschau).

    `bekannt` sammelt die Schlüssel schon gelesener Belege über mehrere Dateien hinweg
    (überlappende Zeiträume, z. B. Jahres- und Monatsexport)."""
    ergebnis = Ergebnis()
    try:
        eintraege, probleme = lies_archiv(inhalt)
    except ArchivUngueltig as fehler:
        ergebnis.probleme.append(str(fehler))
        return ergebnis
    ergebnis.probleme.extend(probleme)
    bekannt = bekannt if bekannt is not None else set()
    kategorien = _kategorien()
    # Lexware kann zwei Belege mit gleichen Daten haben (z. B. dieselbe Rechnung zweimal gebucht
    # und zweimal bezahlt). Unterschieden werden sie an der Beleg-ID (guid), nicht an den Daten.
    vorkommen: Counter = Counter()

    stornos = {
        ("positiv", e.art, e.rechnungsnr, e.partner, -e.gesamt_cent)
        for e in eintraege
        if e.gesamt_cent < 0
    }
    # Erst die Rechnungen, dann ihre Stornos: so findet jeder Storno sein Original.
    for e in sorted(eintraege, key=lambda x: x.gesamt_cent < 0):
        if ("guid", e.guid) in bekannt:
            ergebnis.uebersprungen.append(f"{_bezeichnung(e)}: kommt in den Dateien doppelt vor")
            continue
        bekannt.add(("guid", e.guid))
        if e.gesamt_cent < 0:
            gegen = ("positiv", e.art, e.rechnungsnr, e.partner, -e.gesamt_cent)
            if ("ausgeglichen", *gegen) in bekannt:
                ergebnis.uebersprungen.append(
                    f"{_bezeichnung(e)}: Storno und Rechnung gleichen sich aus, nicht übernommen"
                )
                continue
            original, schon_storniert = _buchung_zum_storno(e)
            if pruefen and (original is not None or gegen in bekannt):
                ergebnis.storniert += 1
            elif original is not None:
                try:
                    storniere(original, nutzer_id)
                    ergebnis.storniert += 1
                except BuchungUngueltig as fehler:
                    db.session.rollback()
                    ergebnis.probleme.append(f"{_bezeichnung(e)}: {fehler}")
            elif schon_storniert:
                ergebnis.uebersprungen.append(f"{_bezeichnung(e)}: Storno ist schon gebucht")
            else:
                ergebnis.gutschriften.append(_bezeichnung(e))
            continue
        if e.gesamt_cent == 0:
            ergebnis.gutschriften.append(_bezeichnung(e))
            continue
        vorkommen[e.schluessel] += 1
        if _anzahl_gebucht(e) >= vorkommen[e.schluessel]:
            ergebnis.uebersprungen.append(f"{_bezeichnung(e)}: ist schon gebucht")
            continue
        # Dieselbe PDF bei einem zweiten Lexware-Beleg dieses Laufs: Beleg teilen. Liegt die Datei
        # schon von früher in steuy, gehört sie zu einer anderen Buchung: nicht doppelt buchen.
        datei_im_lauf = bool(e.pdf) and ("datei", _sha(e.pdf)) in bekannt
        if (
            e.pdf
            and not datei_im_lauf
            and db.session.execute(select(Beleg.id).where(Beleg.sha256 == _sha(e.pdf))).first()
        ):
            ergebnis.uebersprungen.append(f"{_bezeichnung(e)}: dieselbe Datei gibt es schon")
            continue

        kategorie, grund = _kategorie_fuer(e, kategorien)
        schluessel = ("positiv", e.art, e.rechnungsnr, e.partner, e.gesamt_cent)
        if kategorie is None and schluessel in stornos:
            # Ein Entwurf lässt sich nicht stornieren; beide wären nur Ballast.
            bekannt.add(("ausgeglichen", *schluessel))
            ergebnis.uebersprungen.append(
                f"{_bezeichnung(e)}: wurde in Lexware storniert, nicht übernommen"
            )
            continue
        prozent = 100
        if ist_bewirtung(e):
            prozent = bewirtung_prozent(e) or 100
        if grund:
            ergebnis.entwurf_gruende[grund] = ergebnis.entwurf_gruende.get(grund, 0) + 1
        elif hinweis := _hinweis_fuer(e, prozent):
            ergebnis.hinweise.append(f"{_bezeichnung(e)}: {hinweis}")

        if e.pdf:
            bekannt.add(("datei", _sha(e.pdf)))

        if pruefen:
            if datei_im_lauf:
                ergebnis.hinweise.append(
                    f"{_bezeichnung(e)}: dieselbe PDF wie ein anderer Lexware-Beleg, beide "
                    "übernommen wie in Lexware. Bitte prüfen, ob doppelt gebucht wurde."
                )
            if (
                e.partner
                and not _finde_kontakt(e)
                and ("kontakt", e.partner.lower()) not in bekannt
            ):
                bekannt.add(("kontakt", e.partner.lower()))
                ergebnis.kontakte_neu += 1
            if kategorie:
                ergebnis.festgeschrieben += 1
                bekannt.add(("positiv", e.art, e.rechnungsnr, e.partner, e.gesamt_cent))
                bekannt.add(("eintrag", e.art, e.rechnungsnr, e.datum, e.gesamt_cent))
                bekannt.add(("geplant", e.guid, e.art, e.rechnungsnr, e.partner, e.gesamt_cent))
            else:
                ergebnis.entwuerfe += 1
                bekannt.add(("geplant_entwurf", e.guid, e.art, e.rechnungsnr))
            continue

        try:
            kontakt = _finde_kontakt(e)
            if e.partner and kontakt is None:
                kontakt = _lege_kontakt_an(e)
                ergebnis.kontakte_neu += 1
            elif kontakt is not None:
                _rolle_ergaenzen(kontakt, e)
            beleg_id = None
            beschreibung = e.info
            if datei_im_lauf:
                # Ein Beleg trägt in steuy nur eine Buchung. Die zweite Lexware-Buchung mit
                # derselben PDF kommt ohne Verknüpfung herein und wird zum Prüfen gemeldet.
                beschreibung = " ".join(
                    filter(None, [e.info, "In Lexware mit derselben PDF wie ein anderer Beleg."])
                )
                ergebnis.hinweise.append(
                    f"{_bezeichnung(e)}: dieselbe PDF wie ein anderer Lexware-Beleg, beide "
                    "übernommen wie in Lexware. Bitte prüfen, ob doppelt gebucht wurde."
                )
            elif e.pdf:
                try:
                    beleg_id = lade_hoch(e.pdf_name or "beleg.pdf", e.pdf, nutzer_id).id
                except BelegVorhanden:
                    db.session.rollback()
                    ergebnis.uebersprungen.append(f"{_bezeichnung(e)}: ist schon in steuy")
                    continue
                except BelegUngueltig as fehler:
                    db.session.rollback()
                    ergebnis.probleme.append(f"{_bezeichnung(e)}: {fehler}")
                    continue
            daten = Buchungsdaten(
                art=e.art,
                belegdatum=e.datum,
                betrag_cent=e.gesamt_cent,
                kategorie_id=kategorie.id if kategorie else None,
                betrieblich_prozent=prozent,
                kontakt_id=kontakt.id if kontakt else None,
                partner=e.partner,
                belegnummer=e.rechnungsnr,
                beschreibung=beschreibung,
                beleg_id=beleg_id,
            )
            buchung = lege_entwurf_an(daten, nutzer_id)
            if kategorie:
                festschreiben(buchung, nutzer_id)
                ergebnis.festgeschrieben += 1
            else:
                ergebnis.entwuerfe += 1
        except (BuchungUngueltig, ValueError) as fehler:
            db.session.rollback()
            ergebnis.probleme.append(f"{_bezeichnung(e)}: {fehler}")

    if not pruefen:
        protokolliere(
            "archiv_import",
            nutzer_id=nutzer_id,
            objekt_typ="import",
            details={
                "festgeschrieben": ergebnis.festgeschrieben,
                "entwuerfe": ergebnis.entwuerfe,
                "kontakte_neu": ergebnis.kontakte_neu,
                "storniert": ergebnis.storniert,
                "uebersprungen": len(ergebnis.uebersprungen),
            },
        )
        db.session.commit()
    return ergebnis


def _sha(inhalt: bytes) -> str:
    import hashlib

    return hashlib.sha256(inhalt).hexdigest()


def _kategorie_fuer(e: Eintrag, kategorien: dict[str, Kategorie]) -> tuple[Kategorie | None, str]:
    """Kategorie und, falls keine gefunden wird, der Grund für den Entwurf."""
    if ist_bewirtung(e):
        # Wie in Lexware: abzugsfähiger Teil als betrieblicher Anteil. Geht er nicht ganzzahlig
        # auf, lässt er sich in steuy nicht abbilden.
        if bewirtung_prozent(e) is None:
            return None, "Bewirtung (Anteil nicht in ganzen Prozent, bitte prüfen)"
        return kategorien.get(BEWIRTUNG_KATEGORIE), ""
    if len(e.posten) > 1:
        return None, "Mehrere Konten in einem Beleg"
    name = KATEGORIE_NACH_KONTO.get(e.konto)
    kategorie = kategorien.get(name) if name else None
    if kategorie is None or kategorie.art != e.art:
        return None, f"Konto {e.konto} {e.kontoname}".strip()
    return kategorie, ""


def _hinweis_fuer(e: Eintrag, prozent: int) -> str | None:
    """Was nach dem Umzug fachlich zu prüfen ist, obwohl es wie in Lexware übernommen wird."""
    if ist_bewirtung(e):
        return (
            f"Bewirtung, {prozent} % als Betriebsausgabe übernommen wie in Lexware "
            "(eine eigene Zeile für Bewirtung gibt es in steuy noch nicht)"
        )
    from app.domain.afa import gwg_grenze_brutto
    from app.services.anlagen import REGELSTEUERSATZ, gwg_grenze_netto

    grenze = gwg_grenze_brutto(gwg_grenze_netto(e.datum.year), REGELSTEUERSATZ)
    if e.art == "ausgabe" and e.konto == "6845" and e.gesamt_cent > grenze:
        return (
            f"Anschaffung über {cent_zu_euro(grenze)}, in Lexware sofort als Ausgabe gebucht. "
            "Bitte prüfen, ob sie abgeschrieben werden muss."
        )
    return None


# ---------- Zahlungen aus dem Lexware-Journal (Betriebsprüferexport) ----------


@dataclass
class JournalErgebnis:
    art: str = "journal"
    erfasst: int = 0
    vorjahr_angelegt: list[str] = field(default_factory=list)
    vorjahr_ohne_datum: list[str] = field(default_factory=list)
    schon_erfasst: int = 0
    entwuerfe: list[str] = field(default_factory=list)
    ohne_treffer: list[str] = field(default_factory=list)
    probleme: list[str] = field(default_factory=list)
    summen: dict[str, int] = field(default_factory=dict)  # Art -> Summe der Zahlungen


@dataclass
class NichtGebraucht:
    """Eine Datei, die für die Zahlungen nicht gebraucht wird (CSV-Liste neben dem Journal)
    oder nur nachschlagen hilft (Beleg-Export)."""

    art: str = "nicht_gebraucht"


@dataclass
class _Ziel:
    buchung: Buchung | None  # None: wird im selben Lauf erst angelegt (Vorschau)
    partner: str | None
    offen_cent: int


def _ziele(art: str, bekannt: set, pruefen: bool) -> tuple[dict, set]:
    """Offene Buchungen je Belegnummer (normalisiert) und die Nummern der Entwürfe."""
    ziele: dict[str, list[_Ziel]] = defaultdict(list)
    entwuerfe: set[str] = set()
    for b in db.session.execute(
        select(Buchung)
        .where(Buchung.art == art, Buchung.storno_von_id.is_(None))
        .order_by(Buchung.belegdatum, Buchung.id)
    ).scalars():
        nummer = normalisiere_nummer(b.belegnummer)
        if b.ist_entwurf:
            entwuerfe.add(nummer)
        elif b.zahlstatus != "storniert":
            ziele[nummer].append(_Ziel(b, b.partner, b.offen_cent))
    if pruefen:
        for merker in bekannt:
            if merker[0] == "geplant" and merker[2] == art:
                ziele[normalisiere_nummer(merker[3])].append(_Ziel(None, merker[4], merker[5]))
            elif merker[0] == "geplant_entwurf" and merker[2] == art:
                entwuerfe.add(normalisiere_nummer(merker[3]))
    return ziele, entwuerfe


def _passend(z: JournalZahlung, kandidaten: list[_Ziel]) -> _Ziel | None:
    """Zuerst der Beleg desselben Partners, der genau diesen Betrag offen hat, dann einer, bei dem
    der Betrag noch hineinpasst (Teilzahlungen)."""
    name = (z.partner or "").lower()
    for bedingung in (
        lambda k: k.offen_cent == z.betrag_cent and (k.partner or "").lower() == name,
        lambda k: k.offen_cent == z.betrag_cent,
        lambda k: k.offen_cent >= z.betrag_cent and (k.partner or "").lower() == name,
        lambda k: k.offen_cent >= z.betrag_cent,
    ):
        treffer = next((k for k in kandidaten if bedingung(k)), None)
        if treffer:
            return treffer
    return None


def _schon_erfasst(z: JournalZahlung, kandidaten: list[_Ziel]) -> bool:
    return any(
        zahlung.datum == z.datum and zahlung.betrag_cent == z.betrag_cent
        for k in kandidaten
        if k.buchung is not None
        for zahlung in k.buchung.zahlungen
    )


def _vorjahresrechnung(z: JournalZahlung, export: BelegExport, nutzer_id: int) -> Buchung:
    """Zahlung auf eine Rechnung, die nicht im Archiv steht (meist aus dem Vorjahr): Einnahme
    anlegen, damit die Zahlung in die EÜR kommt. Rechnungsdatum und PDF kommen aus dem
    Beleg-Export. Das Journal nennt bei der Zahlung nur ihr eigenes Datum; ohne Beleg-Export
    steht deshalb das Zahlungsdatum als Belegdatum da (der Import weist darauf hin)."""
    gefunden = export.finde("einnahme", z.belegnummer)
    beleg_id = None
    if gefunden:
        eintrag_export, datei = gefunden
        try:
            beleg_id = lade_hoch(eintrag_export.dateiname.rsplit("/", 1)[-1], datei, nutzer_id).id
        except BelegVorhanden:
            db.session.rollback()
        except BelegUngueltig:
            db.session.rollback()
    eintrag = Eintrag(
        guid=f"journal-{z.zeile}",
        art="einnahme",
        datum=gefunden[0].datum if gefunden else z.datum,
        faellig=None,
        rechnungsnr=z.belegnummer,
        partner_nr=int(z.partner_konto) if z.partner_konto.isdigit() else None,
        partner=z.partner,
        ort=None,
        ust_idnr=None,
        info="Rechnung aus Lexware, aus dem Buchungsjournal übernommen"
        + ("" if gefunden else " (Rechnungsdatum unbekannt, ohne PDF)"),
    )
    kontakt = _finde_kontakt(eintrag)
    if eintrag.partner and kontakt is None:
        kontakt = _lege_kontakt_an(eintrag)
    elif kontakt is not None:
        _rolle_ergaenzen(kontakt, eintrag)
    buchung = lege_entwurf_an(
        Buchungsdaten(
            art="einnahme",
            belegdatum=eintrag.datum,
            betrag_cent=z.betrag_cent,
            kategorie_id=_kategorien()["Umsatzerlöse"].id,
            betrieblich_prozent=100,
            kontakt_id=kontakt.id if kontakt else None,
            partner=z.partner,
            belegnummer=z.belegnummer,
            beschreibung=eintrag.info,
            beleg_id=beleg_id,
        ),
        nutzer_id,
    )
    festschreiben(buchung, nutzer_id)
    return buchung


def uebernehme_journal(
    inhalt: bytes,
    nutzer_id: int,
    pruefen: bool = False,
    bekannt: set | None = None,
    belege: BelegExport | None = None,
) -> JournalErgebnis:
    """Trägt die Zahlungen aus dem Lexware-Journal bei den übernommenen Buchungen ein, mit dem
    Buchungsdatum aus Lexware. So ergibt die EÜR dieselben Beträge wie in Lexware.

    Zugeordnet wird über Art und Belegnummer, bei mehreren Belegen mit derselben Nummer über
    Partner und offenen Betrag. Einnahmen ohne Beleg im Archiv (Rechnung aus dem Vorjahr) legt der
    Import aus dem Journal an. Schon erfasste Zahlungen (gleicher Tag, gleicher Betrag) werden
    übersprungen, so lässt sich der Import wiederholen. `belege` (Beleg-Export) liefert für diese
    Rechnungen Datum und PDF."""
    ergebnis = JournalErgebnis()
    belege = belege or BelegExport()
    try:
        zahlungen, probleme = lies_zahlungen(inhalt)
    except JournalUngueltig as fehler:
        ergebnis.probleme.append(str(fehler))
        return ergebnis
    ergebnis.probleme.extend(probleme)
    bekannt = bekannt if bekannt is not None else set()
    ziele = {art: _ziele(art, bekannt, pruefen) for art in ("einnahme", "ausgabe")}
    summen: Counter = Counter()

    for z in sorted(zahlungen, key=lambda x: (x.datum, x.zeile)):
        offene, entwuerfe = ziele[z.art]
        nummer = normalisiere_nummer(z.belegnummer)
        kandidaten = offene.get(nummer, []) if nummer else []
        if _schon_erfasst(z, kandidaten):
            ergebnis.schon_erfasst += 1
            continue
        ziel = _passend(z, kandidaten)
        try:
            if ziel is None and nummer in entwuerfe:
                ergebnis.entwuerfe.append(z.bezeichnung)
                continue
            if ziel is None and z.art == "einnahme" and not kandidaten:
                gefunden = belege.finde("einnahme", z.belegnummer)
                text = f"{z.belegnummer or 'ohne Nummer'} ({cent_zu_euro(z.betrag_cent)})"
                if gefunden:
                    text += f" vom {gefunden[0].datum:%d.%m.%Y} mit PDF"
                else:
                    ergebnis.vorjahr_ohne_datum.append(z.belegnummer or "ohne Nummer")
                ergebnis.vorjahr_angelegt.append(text)
                if not pruefen:
                    buchung = _vorjahresrechnung(z, belege, nutzer_id)
                    ziel = _Ziel(buchung, buchung.partner, buchung.offen_cent)
                    offene[nummer].append(ziel)
                else:
                    summen[z.art] += z.betrag_cent
                    ergebnis.erfasst += 1
                    continue
            if ziel is None:
                ergebnis.ohne_treffer.append(
                    f"{z.bezeichnung} über {cent_zu_euro(z.betrag_cent)} "
                    "(keine offene Buchung mit dieser Nummer und diesem Betrag)"
                )
                continue
            if not pruefen:
                erfasse_zahlung(
                    ziel.buchung,
                    datum=z.datum,
                    betrag_cent=z.betrag_cent,
                    zahlungsart="sonstige",
                    notiz="Zahlung aus dem Lexware-Buchungsjournal",
                    nutzer_id=nutzer_id,
                )
            ziel.offen_cent -= z.betrag_cent
            summen[z.art] += z.betrag_cent
            ergebnis.erfasst += 1
        except (ZahlungUngueltig, BuchungUngueltig, ValueError) as fehler:
            db.session.rollback()
            ergebnis.probleme.append(f"{z.bezeichnung}: {fehler}")

    ergebnis.summen = dict(summen)
    if not pruefen:
        protokolliere(
            "zahlungen_aus_journal",
            nutzer_id=nutzer_id,
            objekt_typ="import",
            details={
                "erfasst": ergebnis.erfasst,
                "vorjahr_angelegt": len(ergebnis.vorjahr_angelegt),
                "ohne_treffer": len(ergebnis.ohne_treffer),
            },
        )
        db.session.commit()
    return ergebnis


# ---------- Zahlungsdaten aus den Lexware-Listen (CSV) ----------


@dataclass
class ZahlungsErgebnis:
    art: str = "zahlungen"
    liste: str = "Ausgaben"
    erfasst: int = 0
    schon_bezahlt: int = 0
    ohne_treffer: list[str] = field(default_factory=list)
    entwuerfe: list[str] = field(default_factory=list)
    mehrdeutig: list[str] = field(default_factory=list)
    probleme: list[str] = field(default_factory=list)


SPALTEN = ("RG-Datum", "RG-Nr.", "Gesamtbetrag", "bezahlt am")


def _tag(wert: str) -> date | None:
    try:
        return datetime.strptime(wert.strip(), "%d.%m.%Y").date()
    except ValueError:
        return None


def ist_zahlungsliste(inhalt: bytes) -> bool:
    try:
        kopf, _ = lies(inhalt)
    except CsvUngueltig:
        return False
    return all(spalte in kopf for spalte in SPALTEN)


MAX_LISTEN_IM_ZIP = 20


def zahlungslisten_im_zip(inhalt: bytes) -> list[bytes]:
    """Alle Zahlungslisten (Eingangs- und Ausgangsrechnungen) aus dem Lexware-ZIP."""
    gefunden = []
    try:
        with zipfile.ZipFile(io.BytesIO(inhalt)) as archiv:
            # Höchstens ein paar Listen und wenige MB: Ein ZIP mit tausenden CSV-Dateien würde
            # sonst jede einzelne entpacken und durchsuchen.
            csv_dateien = [
                i
                for i in archiv.infolist()
                if i.filename.lower().endswith(".csv") and i.file_size <= 2 * 1024 * 1024
            ]
            for info in csv_dateien[:MAX_LISTEN_IM_ZIP]:
                daten = archiv.read(info.filename)
                if ist_zahlungsliste(daten):
                    gefunden.append(daten)
    except zipfile.BadZipFile:
        return []
    return gefunden


def _art_der_liste(kopf: list[str]) -> str:
    """Die Liste der Ausgangsrechnungen hat eine Kundennummer, die der Eingangsrechnungen eine
    Lieferantennummer."""
    return "einnahme" if any(k.lower().startswith("kunde") for k in kopf) else "ausgabe"


def _offene_buchungen(art: str) -> dict[tuple, list]:
    gefunden: dict[tuple, list] = defaultdict(list)
    abfrage = select(Buchung).where(
        Buchung.art == art,
        Buchung.status == "festgeschrieben",
        Buchung.storno_von_id.is_(None),
    )
    for b in db.session.execute(abfrage).scalars():
        if b.zahlstatus == "offen":
            gefunden[(b.belegnummer, b.belegdatum, b.betrag_cent)].append(b)
    return gefunden


def _entwurfs_schluessel(art: str) -> set[tuple]:
    abfrage = select(Buchung).where(Buchung.art == art, Buchung.status == "entwurf")
    return {
        (b.belegnummer, b.belegdatum, b.betrag_cent) for b in db.session.execute(abfrage).scalars()
    }


def uebernehme_zahlungen(
    inhalt: bytes, nutzer_id: int, pruefen: bool = False, bekannt: set | None = None
) -> ZahlungsErgebnis:
    """Trägt „bezahlt am“ aus der Lexware-Liste bei den importierten Ausgaben oder Einnahmen ein.

    Zuerst mit Rechnungsnummer, Datum und Betrag, sonst mit Datum und Betrag, wenn das
    eindeutig ist. In der Vorschau zählen auch die Belege, die der Archivimport im selben Lauf
    erst anlegen würde."""
    ergebnis = ZahlungsErgebnis()
    try:
        kopf, zeilen = lies(inhalt)
    except CsvUngueltig as fehler:
        ergebnis.probleme.append(str(fehler))
        return ergebnis
    if not all(spalte in kopf for spalte in SPALTEN):
        ergebnis.probleme.append("Das ist keine Lexware-Liste mit „bezahlt am“.")
        return ergebnis
    spalte = {name: kopf.index(name) for name in SPALTEN}
    art = _art_der_liste(kopf)
    ergebnis.liste = "Einnahmen" if art == "einnahme" else "Ausgaben"
    kandidaten = _offene_buchungen(art)
    if pruefen:
        for merker in bekannt or ():
            if merker[0] == "eintrag" and merker[1] == art:
                kandidaten[(merker[2], merker[3], merker[4])].append(None)

    # Zeilen nach Schlüssel bündeln
    nach_schluessel: dict[tuple, list[tuple[str, date | None]]] = defaultdict(list)
    for zeile in zeilen:
        if not any(f.strip() for f in zeile):
            continue
        try:
            datum = _tag(zeile[spalte["RG-Datum"]])
            cent = euro_zu_cent(zeile[spalte["Gesamtbetrag"]])
        except (GeldFormatFehler, IndexError):
            ergebnis.probleme.append(f"Zeile ohne lesbaren Betrag: {zeile[:2]}")
            continue
        bezeichnung = f"{zeile[spalte['RG-Datum']]} {zeile[spalte['RG-Nr.']] or 'ohne Nummer'}"
        nach_schluessel[(zeile[spalte["RG-Nr."]] or None, datum, cent)].append(
            (bezeichnung, _tag(zeile[spalte["bezahlt am"]]))
        )

    entwuerfe = _entwurfs_schluessel(art)
    unerledigt: dict[tuple, list] = {}
    for schluessel, zeilen_dazu in nach_schluessel.items():
        if schluessel in entwuerfe and schluessel not in kandidaten:
            ergebnis.entwuerfe.extend(bezeichnung for bezeichnung, _ in zeilen_dazu)
            continue
        passende = kandidaten.get(schluessel, [])
        if not passende:
            unerledigt[schluessel] = zeilen_dazu
            continue
        _verbuche(schluessel, zeilen_dazu, passende, ergebnis, nutzer_id, pruefen)

    # Zweiter Versuch ohne Rechnungsnummer (Sonderzeichen werden von Lexware unterschiedlich
    # exportiert), nur wenn Datum und Betrag genau einen offenen Beleg treffen.
    for (_nr, datum, cent), zeilen_dazu in unerledigt.items():
        passende = [
            b
            for (_n, d, c), liste in kandidaten.items()
            if (d, c) == (datum, cent)
            for b in liste
            if b is None or b.zahlstatus == "offen"
        ]
        if len(passende) == 1 and len(zeilen_dazu) == 1:
            _verbuche(("", datum, cent), zeilen_dazu, passende, ergebnis, nutzer_id, pruefen)
        else:
            for bezeichnung, _ in zeilen_dazu:
                ergebnis.ohne_treffer.append(bezeichnung)

    if not pruefen:
        protokolliere(
            "zahlungen_aus_liste",
            nutzer_id=nutzer_id,
            objekt_typ="import",
            details={"erfasst": ergebnis.erfasst, "ohne_treffer": len(ergebnis.ohne_treffer)},
        )
        db.session.commit()
    return ergebnis


def _verbuche(schluessel, zeilen_dazu, passende, ergebnis, nutzer_id, pruefen) -> None:
    daten = {tag for _, tag in zeilen_dazu}
    if len(zeilen_dazu) > len(passende) or (len(zeilen_dazu) > 1 and len(daten) > 1):
        for bezeichnung, _ in zeilen_dazu:
            ergebnis.mehrdeutig.append(bezeichnung)
        return
    for (bezeichnung, tag), buchung in zip(zeilen_dazu, passende, strict=False):
        if tag is None:
            ergebnis.ohne_treffer.append(f"{bezeichnung} (ohne Zahlungsdatum)")
        elif pruefen or buchung is None:
            ergebnis.erfasst += 1
        else:
            try:
                erfasse_zahlung(
                    buchung,
                    datum=tag,
                    betrag_cent=buchung.betrag_cent,
                    zahlungsart="sonstige",
                    notiz="Zahlungsdatum aus Lexware-Liste",
                    nutzer_id=nutzer_id,
                )
                ergebnis.erfasst += 1
            except (ZahlungUngueltig, ValueError) as fehler:
                db.session.rollback()
                ergebnis.probleme.append(f"{bezeichnung}: {fehler}")


# ---------- Stand nach dem Import: Was fehlt noch? ----------


@dataclass
class Nachher:
    """Offene Punkte nach dem Umzug, damit nichts vergessen wird."""

    offen: dict[int, dict[str, int]] = field(default_factory=dict)  # Jahr -> Art -> Anzahl
    entwuerfe: int = 0
    hoechste_nummer: str | None = None  # höchste übernommene Rechnungsnummer
    naechste_nummer: int | None = None  # Vorschlag für den Nummernkreis, falls nötig
    stellen: int | None = None

    @property
    def offene_einnahmen(self) -> int:
        return sum(j.get("einnahme", 0) for j in self.offen.values())


def stand_nach_import() -> Nachher:
    from app.services.rechnungseinstellungen import rechnungskreis

    nachher = Nachher()
    offen: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    buchungen = db.session.execute(select(Buchung).where(Buchung.storno_von_id.is_(None))).scalars()
    kreis = rechnungskreis()
    praefix = (kreis.praefix or "").upper()
    hoechste = None
    for b in buchungen:
        if b.status == "entwurf":
            nachher.entwuerfe += 1
            continue
        if b.zahlstatus == "offen":
            offen[b.belegdatum.year][b.art] += 1
        if b.art == "einnahme" and b.belegnummer:
            treffer = re.fullmatch(r"([A-Za-z]*)(\d+)", b.belegnummer.strip())
            if treffer and treffer.group(1).upper() == praefix:
                zahl = int(treffer.group(2))
                if hoechste is None or zahl > hoechste[0]:
                    hoechste = (zahl, len(treffer.group(2)), b.belegnummer.strip())
    nachher.offen = {jahr: dict(arten) for jahr, arten in sorted(offen.items())}
    if hoechste:
        nachher.hoechste_nummer = hoechste[2]
        if hoechste[0] >= kreis.naechste_nummer:
            nachher.naechste_nummer = hoechste[0] + 1
            nachher.stellen = max(kreis.stellen, hoechste[1])
    return nachher
