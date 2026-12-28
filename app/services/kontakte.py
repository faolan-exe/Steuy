import re
from datetime import date

from sqlalchemy import String, cast, func, or_, select

from app.domain.stammdaten import KUNDENNUMMER_START, LIEFERANTENNUMMER_START, naechste_nummer
from app.extensions import db
from app.models import Ansprechpartner, Kontakt, Kontaktweg
from app.services.protokoll import protokolliere
from app.services.suchnorm import enthaelt

TYPEN = {"kunde": (True, False), "lieferant": (False, True), "beides": (True, True)}


def _bereinige(daten: dict) -> dict:
    sauber = {}
    for feld in Kontakt.FELDER:
        wert = daten.get(feld)
        wert = wert.strip() if isinstance(wert, str) else wert
        # 0 ist eine Angabe (Zahlungsziel: sofort), leerer Text keine
        sauber[feld] = None if wert == "" else wert
    sauber["land"] = sauber["land"] or "Deutschland"
    sauber["tags"] = list(sauber["tags"] or [])
    sauber["liefer_land"] = (
        (sauber["liefer_land"] or sauber["land"])
        if any(sauber[f"liefer_{teil}"] for teil in ("name", "zusatz", "strasse", "plz", "ort"))
        else None
    )
    if sauber["email"]:
        sauber["email"] = sauber["email"].lower()
    # Nur die Namensfelder der gewählten Art behalten.
    if sauber["art"] == "firma":
        sauber.update(anrede=None, vorname=None, nachname=None)
    else:
        sauber["firmenname"] = None
    return sauber


def _setze_liste(kontakt: Kontakt, name: str, klasse, zeilen: list[dict]) -> bool:
    """Ansprechpartner oder Kontaktwege ersetzen. Gibt zurück, ob sich etwas geändert hat."""
    neu = []
    for zeile in zeilen:
        werte = {
            feld: (wert.strip() or None) if isinstance(wert := zeile.get(feld), str) else wert
            for feld in klasse.FELDER
        }
        if werte.get("email"):
            werte["email"] = werte["email"].lower()
        neu.append(werte)
    bisher = [{feld: getattr(x, feld) for feld in klasse.FELDER} for x in getattr(kontakt, name)]
    if neu == bisher:
        return False
    setattr(kontakt, name, [klasse(position=nr, **w) for nr, w in enumerate(neu, start=1)])
    return True


def _setze_listen(kontakt: Kontakt, daten: dict) -> list[str]:
    return [
        name
        for name, klasse in (("ansprechpartner", Ansprechpartner), ("kontaktwege", Kontaktweg))
        if name in daten and _setze_liste(kontakt, name, klasse, daten[name])
    ]


def _setze_nummern(kontakt: Kontakt, daten: dict) -> list[str]:
    """Selbst gewählte Nummern. Ohne Angabe bleibt die alte oder steuy vergibt die nächste."""
    geaendert = []
    for feld, passt in (
        ("kundennummer", kontakt.ist_kunde),
        ("lieferantennummer", kontakt.ist_lieferant),
    ):
        if passt and daten.get(feld) and daten[feld] != getattr(kontakt, feld):
            setattr(kontakt, feld, daten[feld])
            geaendert.append(feld)
    return geaendert


def _vergib_nummern(kontakt: Kontakt) -> None:
    # Ohne Autoflush, sonst würde der halb geänderte Kontakt vor der Nummernvergabe gespeichert.
    with db.session.no_autoflush:
        if kontakt.ist_kunde and kontakt.kundennummer is None:
            hoechste = db.session.execute(select(func.max(Kontakt.kundennummer))).scalar()
            kontakt.kundennummer = naechste_nummer(hoechste, KUNDENNUMMER_START)
        if kontakt.ist_lieferant and kontakt.lieferantennummer is None:
            hoechste = db.session.execute(select(func.max(Kontakt.lieferantennummer))).scalar()
            kontakt.lieferantennummer = naechste_nummer(hoechste, LIEFERANTENNUMMER_START)


def typ_von(kontakt: Kontakt) -> str:
    if kontakt.ist_kunde and kontakt.ist_lieferant:
        return "beides"
    return "kunde" if kontakt.ist_kunde else "lieferant"


def lege_kontakt_an(daten: dict, nutzer_id: int) -> Kontakt:
    ist_kunde, ist_lieferant = TYPEN[daten["typ"]]
    kontakt = Kontakt(
        **_bereinige(daten),
        ist_kunde=ist_kunde,
        ist_lieferant=ist_lieferant,
        mahnsperre=bool(daten.get("mahnsperre")),
    )
    _setze_nummern(kontakt, daten)
    _setze_listen(kontakt, daten)
    _vergib_nummern(kontakt)
    db.session.add(kontakt)
    db.session.flush()
    protokolliere(
        "kontakt_angelegt", nutzer_id=nutzer_id, objekt_typ="kontakt", objekt_id=kontakt.id
    )
    db.session.commit()
    return kontakt


def aendere_kontakt(kontakt: Kontakt, daten: dict, nutzer_id: int) -> list[str]:
    """Übernimmt Änderungen. Protokolliert nur die Feldnamen, keine Personendaten."""
    neu = _bereinige(daten)
    neu["ist_kunde"], neu["ist_lieferant"] = TYPEN[daten["typ"]]
    neu["mahnsperre"] = bool(daten.get("mahnsperre"))
    geaendert = sorted(feld for feld, wert in neu.items() if getattr(kontakt, feld) != wert)
    for feld in geaendert:
        setattr(kontakt, feld, neu[feld])
    geaendert = sorted(geaendert + _setze_nummern(kontakt, daten) + _setze_listen(kontakt, daten))
    if geaendert:
        _vergib_nummern(kontakt)
        protokolliere(
            "kontakt_geaendert",
            nutzer_id=nutzer_id,
            objekt_typ="kontakt",
            objekt_id=kontakt.id,
            details={"felder": geaendert},
        )
        db.session.commit()
    return geaendert


def aendere_grunddaten(kontakt: Kontakt, daten: dict, nutzer_id: int) -> list[str]:
    """Ändert nur die übergebenen Felder, alle anderen behalten ihren Wert."""
    bisher = {feld: getattr(kontakt, feld) for feld in Kontakt.FELDER}
    alles = {**bisher, "typ": typ_von(kontakt), "mahnsperre": kontakt.mahnsperre}
    alles.update((feld, wert) for feld, wert in daten.items() if feld in Kontakt.FELDER)
    return aendere_kontakt(kontakt, alles, nutzer_id)


def letzte_belege(uebersicht: dict, anzahl: int = 5) -> list[tuple[str, object]]:
    """Die neuesten Rechnungen, Angebote und Buchungen aus uebersicht()."""
    belege = [("rechnung", r) for r in uebersicht["rechnungen"] + uebersicht["angebote"]]
    belege += [("buchung", b) for b in uebersicht["buchungen"]]

    def tag(eintrag) -> date:
        typ, beleg = eintrag
        wert = beleg.rechnungsdatum if typ == "rechnung" else beleg.belegdatum
        return wert or date.min

    return sorted(belege, key=tag, reverse=True)[:anzahl]


def setze_archiviert(kontakt: Kontakt, archiviert: bool, nutzer_id: int) -> None:
    if kontakt.archiviert == archiviert:
        return
    kontakt.archiviert = archiviert
    protokolliere(
        "kontakt_archiviert" if archiviert else "kontakt_reaktiviert",
        nutzer_id=nutzer_id,
        objekt_typ="kontakt",
        objekt_id=kontakt.id,
    )
    db.session.commit()


_ANREDEN = {"herr", "frau", "dr", "prof", "familie", "fam", "divers"}


def namensschluessel(text: str | None) -> frozenset[str]:
    """„Mustermann, Max“, „Herr Dr. Max Mustermann“ und „max  mustermann“ ergeben denselben
    Schlüssel: Wörter ohne Satzzeichen, Groß/Klein und Anrede, Reihenfolge egal."""
    woerter = re.findall(r"[\wäöüß]+", (text or "").casefold())
    return frozenset(w for w in woerter if w not in _ANREDEN)


def gleichnamige_kontakte(name: str | None, ausser_id: int | None = None) -> list[Kontakt]:
    """Aktive Kontakte mit gleichem Namen (für Dubletten-Hinweis und Zuordnung)."""
    schluessel = namensschluessel(name)
    if not schluessel:
        return []
    kandidaten = db.session.execute(select(Kontakt).where(Kontakt.archiviert.is_(False))).scalars()
    return [
        k
        for k in kandidaten
        if k.id != ausser_id
        and schluessel in (namensschluessel(k.name), namensschluessel(k.briefname))
    ]


def gib_tag(kontakt: Kontakt, tag: str, nutzer_id: int) -> bool:
    """Einen Tag ergänzen. False, wenn der Kontakt ihn schon hat."""
    if tag.casefold() in {t.casefold() for t in kontakt.tags}:
        return False
    kontakt.tags = [*kontakt.tags, tag]
    protokolliere(
        "kontakt_geaendert",
        nutzer_id=nutzer_id,
        objekt_typ="kontakt",
        objekt_id=kontakt.id,
        details={"felder": ["tags"]},
    )
    db.session.commit()
    return True


def alle_tags() -> list[str]:
    werte = select(func.unnest(Kontakt.tags)).where(Kontakt.archiviert.is_(False)).distinct()
    return sorted(db.session.execute(werte).scalars(), key=str.casefold)


def suche_kontakte(
    text: str, filter: str = "alle", archiv: bool = False, tag: str = ""
) -> list[Kontakt]:
    abfrage = select(Kontakt).where(Kontakt.archiviert.is_(archiv))
    if tag:
        abfrage = abfrage.where(Kontakt.tags.contains([tag]))
    if filter == "kunden":
        abfrage = abfrage.where(Kontakt.ist_kunde)
    elif filter == "lieferanten":
        abfrage = abfrage.where(Kontakt.ist_lieferant)

    text = text.strip()
    if text:
        muster = f"%{text}%"
        abfrage = abfrage.where(
            or_(
                *(
                    enthaelt(feld, text)
                    for feld in (
                        Kontakt.firmenname,
                        Kontakt.vorname,
                        Kontakt.nachname,
                        Kontakt.ort,
                        Kontakt.email,
                    )
                ),
                Kontakt.ansprechpartner.any(
                    or_(
                        *(
                            enthaelt(feld, text)
                            for feld in (
                                Ansprechpartner.vorname,
                                Ansprechpartner.nachname,
                                Ansprechpartner.email,
                            )
                        )
                    )
                ),
                Kontakt.kontaktwege.any(enthaelt(Kontaktweg.wert, text)),
                enthaelt(func.array_to_string(Kontakt.tags, " "), text),
                cast(Kontakt.kundennummer, String).like(muster),
                cast(Kontakt.lieferantennummer, String).like(muster),
            )
        )

    sortname = func.lower(func.coalesce(Kontakt.firmenname, Kontakt.nachname))
    return list(db.session.execute(abfrage.order_by(sortname, Kontakt.vorname)).scalars())


def uebersicht(kontakt: Kontakt, heute: date | None = None) -> dict:
    """Alles zu einem Kontakt: Rechnungen, Angebote, Buchungen und was noch offen ist."""
    from app.domain.zahlung import ist_ueberfaellig
    from app.models import Buchung, Rechnung

    heute = heute or date.today()
    belege = list(
        db.session.execute(
            select(Rechnung)
            .where(Rechnung.kontakt_id == kontakt.id)
            .order_by(Rechnung.rechnungsdatum.desc(), Rechnung.id.desc())
        ).scalars()
    )
    rechnungen = [r for r in belege if r.belegart in ("rechnung", "korrektur")]
    angebote = [r for r in belege if r.belegart == "angebot"]
    buchungen = list(
        db.session.execute(
            select(Buchung)
            .where(Buchung.kontakt_id == kontakt.id)
            .order_by(Buchung.belegdatum.desc(), Buchung.id.desc())
        ).scalars()
    )
    offen = [r for r in rechnungen if r.offen_cent > 0]
    return {
        "rechnungen": rechnungen,
        "angebote": angebote,
        "buchungen": buchungen,
        "offen_cent": sum(r.offen_cent for r in offen),
        "anzahl_offen": len(offen),
        "ueberfaellig": [r for r in offen if ist_ueberfaellig(r.faellig_am, r.status, heute)],
        "umsatz_cent": sum(r.bezahlt_cent for r in rechnungen if not r.ist_entwurf),
        "offene_angebote": [a for a in angebote if a.status == "offen"],
        "zu_zahlen_cent": sum(b.offen_cent for b in buchungen if not b.ist_entwurf),
        "ausgaben_cent": sum(
            b.betrag_cent for b in buchungen if b.art == "ausgabe" and b.status == "festgeschrieben"
        ),
    }
