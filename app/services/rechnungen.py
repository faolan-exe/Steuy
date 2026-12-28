"""Rechnungen: Entwurf bearbeiten, finalisieren, PDF ablegen."""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime

from sqlalchemy import select

from app.domain.eu import REVERSE_CHARGE_TEXT, ist_eu_ausland
from app.domain.geld import cent_zu_euro
from app.domain.iban import IbanFehler, pruefe_iban
from app.domain.rechnung import (
    Position,
    faellig_am,
    fehlende_pflichtangaben,
    formatiere_nummer,
    positionsbetrag,
    summe,
)
from app.extensions import db
from app.models import (
    BELEGARTEN,
    Artikel,
    Gewerbe,
    Kontakt,
    Nummernkreis,
    Rechnung,
    Rechnungsposition,
)
from app.services import ablage
from app.services.einrichtung import aktuelles_gewerbe, grenze
from app.services.protokoll import protokolliere


class NichtBearbeitbar(RuntimeError):
    pass


class NichtFinalisierbar(ValueError):
    def __init__(self, fehler: list[str]):
        super().__init__("; ".join(fehler))
        self.fehler = fehler


@dataclass
class Kopfdaten:
    kontakt_id: int | None
    empfaenger_name: str | None
    empfaenger_zusatz: str | None
    empfaenger_strasse: str | None
    empfaenger_plz: str | None
    empfaenger_ort: str | None
    empfaenger_land: str | None
    rechnungsdatum: date
    leistung_art: str
    leistung_von: date | None
    leistung_bis: date | None
    titel: str
    einleitung: str | None
    nachbemerkung: str | None
    hinweis_steuerbefreiung: str | None
    zahlungsziel_tage: int
    qr_ueberweisung: bool
    skonto_bp: int = 0
    skonto_tage: int | None = None
    # Angebot: Unterschrift im Kundenportal verlangen
    unterschrift_verlangt: bool = False


@dataclass
class Positionsdaten:
    typ: str
    bezeichnung: str
    beschreibung: str | None = None
    menge_tausendstel: int = 1000
    einheit: str | None = None
    einzelpreis_cent: int = 0
    rabatt_bp: int = 0
    artikel_id: int | None = None
    extra: dict = field(default_factory=dict)


def sperre(beleg: Rechnung) -> None:
    """Sperrt den Beleg bis zum Ende der Transaktion und liest ihn neu. So wirkt ein Doppelklick
    nur einmal: Die zweite Anfrage wartet und sieht dann den Stand nach der ersten."""
    db.session.execute(select(Rechnung.id).where(Rechnung.id == beleg.id).with_for_update())
    db.session.expire(beleg)


def _pruefe_entwurf(rechnung: Rechnung) -> None:
    if not rechnung.ist_entwurf:
        raise NichtBearbeitbar("Finalisierte Rechnungen können nicht mehr geändert werden.")


def neuer_entwurf(
    nutzer_id: int,
    belegart: str = "rechnung",
    bezug_id: int | None = None,
    kontakt: Kontakt | None = None,
    ausgangsbeleg: bool = False,
) -> Rechnung:
    from app.services.kundenportal import getrennt

    gewerbe = aktuelles_gewerbe()
    ist_rechnung = belegart == "rechnung"
    rechnung = Rechnung(
        belegart=belegart,
        bezug_id=bezug_id,
        rechnungsdatum=date.today(),
        leistung_art="leistungsdatum",
        leistung_von=date.today(),
        titel=BELEGARTEN[belegart],
        einleitung=gewerbe.rechnung_einleitung if ist_rechnung else None,
        nachbemerkung=gewerbe.rechnung_nachbemerkung,
        hinweis_steuerbefreiung=gewerbe.hinweis_steuerbefreiung,
        zahlungsziel_tage=gewerbe.zahlungsziel_tage,
        qr_ueberweisung=ist_rechnung and bool(gewerbe.iban),
        ausgangsbeleg=ist_rechnung and ausgangsbeleg,
        # Von Anfang an eingeschaltet, abschalten lässt es sich im Editor. Nur mit dem
        # getrennten Kundenportal: Die eingebauten Kundenseiten haben kein Unterschriftenfeld.
        unterschrift_verlangt=belegart == "angebot" and getrennt(gewerbe),
    )
    if kontakt is not None:
        rechnung.kontakt_id = kontakt.id
        for feld, wert in empfaenger_aus_kontakt(kontakt).items():
            setattr(rechnung, feld, wert)
        if belegart in ("rechnung", "angebot"):
            _uebernimm_konditionen(rechnung, kontakt)
    rechnung.positionen.append(
        Rechnungsposition(
            position=1,
            typ="artikel",
            bezeichnung="",
            rabatt_bp=(kontakt.rabatt_bp or 0) if kontakt else 0,
        )
    )
    db.session.add(rechnung)
    db.session.flush()
    protokolliere(
        "rechnung_entwurf", nutzer_id=nutzer_id, objekt_typ="rechnung", objekt_id=rechnung.id
    )
    db.session.commit()
    return rechnung


def _uebernimm_konditionen(rechnung: Rechnung, kontakt: Kontakt) -> None:
    """Vereinbarte Konditionen als Vorgabe, im Entwurf bleibt alles änderbar. Wechselt man den
    Kunden im Editor, erledigt dasselbe positionen.js."""
    if kontakt.zahlungsziel_tage is not None:
        rechnung.zahlungsziel_tage = kontakt.zahlungsziel_tage
    # Eine Skontofrist, die nicht vor dem Zahlungsziel endet, ergibt keinen gültigen Beleg
    if kontakt.skonto_bp and (kontakt.skonto_tage or 0) < rechnung.zahlungsziel_tage:
        rechnung.skonto_bp = kontakt.skonto_bp
        rechnung.skonto_tage = kontakt.skonto_tage
    if kontakt.lieferzeile:
        rechnung.nachbemerkung = "\n".join(
            t for t in (rechnung.nachbemerkung, kontakt.lieferzeile) if t
        )


def empfaenger_aus_kontakt(kontakt: Kontakt) -> dict:
    return {
        "empfaenger_name": kontakt.briefname,
        "empfaenger_zusatz": kontakt.briefzusatz,
        "empfaenger_strasse": kontakt.strasse,
        "empfaenger_plz": kontakt.plz,
        "empfaenger_ort": kontakt.ort,
        "empfaenger_land": kontakt.land,
    }


def speichere_entwurf(
    rechnung: Rechnung, kopf: Kopfdaten, positionen: list[Positionsdaten]
) -> None:
    """Ersetzt Kopf und Positionen eines Entwurfs und berechnet die Beträge neu."""
    fuelle_entwurf(rechnung, kopf, positionen)
    db.session.commit()


def fuelle_entwurf(rechnung: Rechnung, kopf: Kopfdaten, positionen: list[Positionsdaten]) -> None:
    """Wie `speichere_entwurf`, aber ohne Commit (für die Vorschau einer Vorlage)."""
    _pruefe_entwurf(rechnung)
    daten = vars(kopf).copy()
    # Neuer Kunde gewählt: Anschrift aus dem Kontakt übernehmen (Momentaufnahme).
    if kopf.kontakt_id and kopf.kontakt_id != rechnung.kontakt_id:
        kontakt = db.session.get(Kontakt, kopf.kontakt_id)
        if kontakt:
            daten.update(empfaenger_aus_kontakt(kontakt))
    elif not kopf.kontakt_id and rechnung.kontakt_id is None and kopf.empfaenger_name:
        # Kunde eingetippt statt ausgewählt: Gibt es genau diesen Kunden schon, verbinden.
        # Die eingetippte Anschrift bleibt. Verbunden wird nur, wenn auch die Postleitzahl
        # dieselbe ist: Zwei Leute können gleich heißen, und ein verbundener Beleg erscheint
        # im Kundenkonto dieses Kunden.
        from app.services.kontakte import gleichnamige_kontakte

        def plz(wert: str | None) -> str:
            return "".join((wert or "").split()).upper()

        treffer = [k for k in gleichnamige_kontakte(kopf.empfaenger_name) if k.ist_kunde]
        if len(treffer) == 1 and plz(kopf.empfaenger_plz) == plz(treffer[0].plz):
            daten["kontakt_id"] = treffer[0].id
    if rechnung.belegart != "angebot":
        daten["unterschrift_verlangt"] = False  # unterschrieben wird nur beim Annehmen
    for feld, wert in daten.items():
        setattr(rechnung, feld, wert)

    rechnung.positionen.clear()
    db.session.flush()
    for nr, p in enumerate(positionen, start=1):
        rechnung.positionen.append(
            Rechnungsposition(
                position=nr,
                typ=p.typ,
                artikel_id=p.artikel_id,
                bezeichnung=p.bezeichnung,
                beschreibung=p.beschreibung,
                menge_tausendstel=p.menge_tausendstel if p.typ == "artikel" else 0,
                einheit=p.einheit if p.typ == "artikel" else None,
                einzelpreis_cent=p.einzelpreis_cent if p.typ == "artikel" else 0,
                rabatt_bp=p.rabatt_bp if p.typ == "artikel" else 0,
                betrag_cent=(
                    positionsbetrag(p.einzelpreis_cent, p.menge_tausendstel, p.rabatt_bp)
                    if p.typ == "artikel"
                    else 0
                ),
            )
        )
    rechnung.summe_cent = summe(
        [
            Position(p.typ, p.einzelpreis_cent, p.menge_tausendstel, p.rabatt_bp)
            for p in rechnung.positionen
        ]
    )


def position_aus_artikel(artikel: Artikel) -> Positionsdaten:
    return Positionsdaten(
        typ="artikel",
        bezeichnung=artikel.bezeichnung,
        beschreibung=artikel.beschreibung,
        einheit=artikel.einheit,
        einzelpreis_cent=artikel.preis_cent,
        artikel_id=artikel.id,
    )


def loesche_entwurf(rechnung: Rechnung, nutzer_id: int) -> None:
    _pruefe_entwurf(rechnung)
    protokolliere(
        "rechnung_entwurf_geloescht",
        nutzer_id=nutzer_id,
        objekt_typ="rechnung",
        objekt_id=rechnung.id,
    )
    db.session.delete(rechnung)
    db.session.commit()


def absender_daten(gewerbe: Gewerbe) -> dict:
    return {
        feld: getattr(gewerbe, feld)
        for feld in (*Gewerbe.FELDER, "kontoinhaber", "iban", "bic", "bank")
    }


def _empfaenger_vollstaendig(rechnung: Rechnung) -> bool:
    return all(
        (wert or "").strip()
        for wert in (rechnung.empfaenger_name, rechnung.empfaenger_strasse, rechnung.empfaenger_ort)
    )


def braucht_e_rechnung(rechnung: Rechnung, gewerbe: Gewerbe) -> bool:
    """E-Rechnung nur mit Name und Anschrift des Empfängers. Eine Kleinbetragsrechnung ohne sie
    (Ausgangsbeleg, auch nur mit Namen) braucht keine und könnte die Pflichtangaben der
    E-Rechnung nicht erfüllen. Über 250 € ist die Anschrift ohnehin Pflicht."""
    return (
        gewerbe.e_rechnung
        and rechnung.belegart in ("rechnung", "korrektur")
        and _empfaenger_vollstaendig(rechnung)
    )


def finalisierungsfehler(rechnung: Rechnung, gewerbe: Gewerbe, regeln: bool = True) -> list[str]:
    """Was vor dem Festschreiben fehlt. regeln=False lässt die (langsame) Prüfung der
    E-Rechnung gegen die amtlichen Regeln aus, finalisiere() prüft sie einmal am fertigen XML."""
    anschrift_empfaenger = rechnung.empfaenger_strasse and rechnung.empfaenger_ort
    anschrift_absender = gewerbe.strasse and gewerbe.plz and gewerbe.ort
    fehler = fehlende_pflichtangaben(
        absender_name=gewerbe.name,
        absender_anschrift=anschrift_absender and f"{gewerbe.strasse}, {gewerbe.plz} {gewerbe.ort}",
        empfaenger_name=rechnung.empfaenger_name,
        empfaenger_anschrift=anschrift_empfaenger
        and f"{rechnung.empfaenger_strasse}, {rechnung.empfaenger_ort}",
        rechnungsdatum=rechnung.rechnungsdatum,
        # Angebote nennen keinen Leistungszeitpunkt als Pflichtangabe
        leistung_von=rechnung.leistung_von if rechnung.ist_rechnung else rechnung.rechnungsdatum,
        hinweis_steuerbefreiung=rechnung.hinweis_steuerbefreiung,
        positionen_mit_betrag=sum(
            1 for p in rechnung.positionen if p.typ == "artikel" and p.bezeichnung
        ),
        kleinbetrag_cent=rechnung.summe_cent
        if rechnung.belegart in ("rechnung", "korrektur")
        else None,
    )
    # § 34a Nr. 2 UStDV: Steuernummer oder USt-IdNr. des Ausstellers gehört auf die Rechnung
    if rechnung.ist_rechnung and not (
        (gewerbe.steuernummer or "").strip() or (gewerbe.ust_idnr or "").strip()
    ):
        fehler.append(
            "Deine Steuernummer fehlt (Einstellungen → Firmendaten). Sie ist Pflichtangabe auf "
            "jeder Rechnung (§ 34a UStDV). Hast du noch keine, frag beim Finanzamt nach."
        )
    if rechnung.leistung_art == "leistungszeitraum" and not rechnung.leistung_bis:
        fehler.append("Ende des Leistungszeitraums fehlt.")
    if (
        rechnung.leistung_bis
        and rechnung.leistung_von
        and rechnung.leistung_bis < rechnung.leistung_von
    ):
        fehler.append("Der Leistungszeitraum endet vor seinem Beginn.")
    if any(p.typ == "artikel" and not p.bezeichnung for p in rechnung.positionen):
        fehler.append("Jede Position braucht eine Bezeichnung.")
    if rechnung.belegart in ("rechnung", "angebot"):
        from app.domain.skonto import SkontoUngueltig, pruefe_skonto

        try:
            pruefe_skonto(rechnung.skonto_bp, rechnung.skonto_tage, rechnung.zahlungsziel_tage)
        except SkontoUngueltig as e:
            fehler.append(str(e))
    if rechnung.summe_cent < 0 and rechnung.belegart != "korrektur":
        fehler.append(
            "Der Gesamtbetrag darf nicht negativ sein. Dafür gibt es Rechnungskorrekturen."
        )
    # Die amtlichen E-Rechnungsregeln erst prüfen, wenn sonst alles stimmt. Sonst stünde jeder
    # Fehler doppelt da, einmal verständlich und einmal als englische Regel (z. B. BR-29).
    if not fehler and braucht_e_rechnung(rechnung, gewerbe):
        from app.services import erechnung_erzeugen

        fehler += erechnung_erzeugen.fehler(rechnung, absender_daten(gewerbe), regeln=regeln)
    if rechnung.qr_ueberweisung and rechnung.ist_rechnung:
        try:
            pruefe_iban(gewerbe.iban or "")
        except IbanFehler:
            fehler.append(
                "Für den QR-Code fehlt eine gültige Bankverbindung (Einstellungen → Rechnungen)."
            )
        if rechnung.summe_cent <= 0:
            fehler.append("Ein QR-Code ist nur bei einem Betrag über 0 € möglich.")
    # Genauer sagen, welcher Teil der Anschrift fehlt
    anfang = "Anschrift des Empfängers fehlt."
    stelle = next((i for i, f in enumerate(fehler) if f.startswith(anfang)), None)
    if stelle is not None:
        teile = [
            name
            for name, wert in (
                ("Straße", rechnung.empfaenger_strasse),
                ("PLZ", rechnung.empfaenger_plz),
                ("Ort", rechnung.empfaenger_ort),
            )
            if not (wert or "").strip()
        ]
        if teile:
            text = " und ".join([", ".join(teile[:-1]), teile[-1]] if len(teile) > 1 else teile)
            fehler[stelle] = (
                f"Anschrift des Empfängers: {text} {'fehlen' if len(teile) > 1 else 'fehlt'}."
                + fehler[stelle][len(anfang) :]
            )
    return fehler


TAGE_BIS_HINWEIS = 60


def pruefhinweise(rechnung: Rechnung, gewerbe: Gewerbe, heute: date | None = None) -> list[str]:
    """Was vor dem Festschreiben auffällt, aber erlaubt ist: typische Tippfehler und
    Vergessenes. Anders als finalisierungsfehler() hält das nicht auf, es fragt nur nach."""
    heute = heute or date.today()
    hinweise = []
    if rechnung.belegart not in ("rechnung", "angebot"):
        return hinweise
    if (
        rechnung.belegart == "rechnung"
        and gewerbe.e_rechnung
        and not _empfaenger_vollstaendig(rechnung)
    ):
        hinweise.append(
            "Ohne vollständige Anschrift des Kunden entsteht keine E-Rechnung, nur das PDF. "
            "Bei Beträgen bis 250 € ist das erlaubt."
        )
    wort = "Angebotsdatum" if rechnung.belegart == "angebot" else "Rechnungsdatum"
    datum = rechnung.rechnungsdatum
    if datum and abs((datum - heute).days) > TAGE_BIS_HINWEIS:
        richtung = "zurück" if datum < heute else "in der Zukunft"
        hinweise.append(
            f"Das {wort} {datum:%d.%m.%Y} liegt mehr als zwei Monate {richtung}. "
            "Ist das Jahr richtig?"
        )
    if datum:
        spaeter = db.session.execute(
            select(Rechnung)
            .where(
                Rechnung.belegart == rechnung.belegart,
                Rechnung.finalisiert_am.is_not(None),
                Rechnung.rechnungsdatum > datum,
            )
            .order_by(Rechnung.rechnungsdatum.desc())
            .limit(1)
        ).scalar_one_or_none()
        if spaeter is not None:
            hinweise.append(
                f"{rechnung.belegname} {spaeter.nummer} ist schon vom "
                f"{spaeter.rechnungsdatum:%d.%m.%Y}. Diese bekäme eine höhere Nummer, "
                f"aber ein früheres Datum ({datum:%d.%m.%Y})."
            )
    if (
        rechnung.ist_rechnung
        and datum
        and rechnung.leistung_von
        and abs((rechnung.leistung_von - datum).days) > 365
    ):
        hinweise.append(
            f"Leistungsdatum ({rechnung.leistung_von:%d.%m.%Y}) und Rechnungsdatum "
            f"({datum:%d.%m.%Y}) liegen über ein Jahr auseinander."
        )
    hinweise += _grenzhinweise(rechnung)
    zeilen = anschriftzeilen(rechnung)
    if zeilen > MAX_ANSCHRIFTZEILEN:
        hinweise.append(
            f"Die Anschrift braucht etwa {zeilen} Zeilen. Ins Sichtfenster eines "
            f"Fensterumschlags passen {MAX_ANSCHRIFTZEILEN}, sonst ist z. B. der Ort verdeckt. "
            "Name oder Adresszusatz kürzen, falls du die Rechnung per Post schickst."
        )
    if reverse_charge_vorschlag(rechnung):
        land = rechnung.empfaenger_land
        hinweise.append(
            f"Kunde in {land}: Ist das ein Unternehmen und berechnest du eine Dienstleistung, "
            "schuldet dein Kunde die Umsatzsteuer in seinem Land (Reverse Charge). Dann muss "
            "„Steuerschuldnerschaft des Leistungsempfängers“ auf die Rechnung, und sie ist bis "
            "zum 15. des Folgemonats auszustellen. Am besten auch seine USt-IdNr. in die "
            "Anschrift schreiben. Bei Privatkunden und Warenlieferungen bleibt es beim "
            "Kleinunternehmer-Hinweis. Eine Zusammenfassende Meldung brauchst du als "
            "Kleinunternehmer nicht."
        )
    if rechnung.ist_rechnung and rechnung.summe_cent > 0 and not (gewerbe.iban or "").strip():
        hinweise.append(
            "Es ist keine Bankverbindung hinterlegt. Auf der Rechnung steht dann kein Konto, "
            "auf das dein Kunde überweisen kann (Einstellungen → Rechnungen)."
        )
    return hinweise


MAX_ANSCHRIFTZEILEN = 6  # DIN 5008: Anschriftzone im Sichtfenster
ZEICHEN_JE_ZEILE = 40  # 85 mm breit, 10 pt


def anschriftzeilen(rechnung: Rechnung) -> int:
    """Geschätzte Zeilen im Anschriftfeld des Briefs, lange Zeilen brechen um."""
    teile = [
        rechnung.empfaenger_name,
        rechnung.empfaenger_zusatz,
        rechnung.empfaenger_strasse,
        f"{rechnung.empfaenger_plz or ''} {rechnung.empfaenger_ort or ''}",
    ]
    if rechnung.empfaenger_land and rechnung.empfaenger_land != "Deutschland":
        teile.append(rechnung.empfaenger_land)
    return sum(max(1, -(-len(t.strip()) // ZEICHEN_JE_ZEILE)) for t in teile if t and t.strip())


def reverse_charge_vorschlag(rechnung: Rechnung) -> bool:
    """Rechnung an jemanden im EU-Ausland, ohne Hinweis auf Reverse Charge."""
    k = rechnung.kontakt
    if k is not None and k.art == "person" and not k.ust_idnr:
        return False  # Privatkunde: Kleinunternehmer-Hinweis passt
    return (
        rechnung.belegart == "rechnung"
        and ist_eu_ausland(rechnung.empfaenger_land)
        and "steuerschuldnerschaft" not in (rechnung.hinweis_steuerbefreiung or "").lower()
    )


def ergaenze_reverse_charge(rechnung: Rechnung, nutzer_id: int) -> None:
    _pruefe_entwurf(rechnung)
    alt = (rechnung.hinweis_steuerbefreiung or "").strip()
    rechnung.hinweis_steuerbefreiung = f"{REVERSE_CHARGE_TEXT}\n{alt}".strip()
    protokolliere(
        "rechnung_reverse_charge", nutzer_id=nutzer_id, objekt_typ="rechnung", objekt_id=rechnung.id
    )
    db.session.commit()


def _grenzhinweise(rechnung: Rechnung) -> list[str]:
    """Kleinunternehmergrenze (§ 19 UStG): Umsatz dieses Jahres (eingegangen und noch offen)
    plus diese Rechnung. Die 25.000 € meldet steuy nur bei der Rechnung, die sie überschreitet."""
    from app.services.zahlungen import kennzahlen

    if rechnung.belegart != "rechnung" or rechnung.summe_cent <= 0 or not rechnung.rechnungsdatum:
        return []
    jahr = rechnung.rechnungsdatum.year
    try:
        g = grenze(jahr)
    except LookupError:
        return []
    werte = kennzahlen(jahr)
    vorher = werte["einnahmen_cent"] + werte["offen_cent"]
    nachher = vorher + rechnung.summe_cent
    if nachher > g.laufendes_jahr_cent:
        return [
            f"Mit dieser Rechnung liegt dein Umsatz {jahr} bei etwa {cent_zu_euro(nachher)} "
            f"und damit über {cent_zu_euro(g.laufendes_jahr_cent)}. Ab dem Umsatz, der diese "
            "Grenze überschreitet, giltst du nicht mehr als Kleinunternehmer und musst "
            "Umsatzsteuer ausweisen. Bitte vor dem Finalisieren mit der Steuerberatung klären."
        ]
    if vorher <= g.vorjahr_cent < nachher:
        return [
            f"Mit dieser Rechnung liegt dein Umsatz {jahr} bei etwa {cent_zu_euro(nachher)} "
            f"und damit über {cent_zu_euro(g.vorjahr_cent)}. Diese Rechnung bleibt ohne "
            f"Umsatzsteuer, aber ab {jahr + 1} gilt die Kleinunternehmerregelung voraussichtlich "
            "nicht mehr. Am besten mit der Steuerberatung besprechen."
        ]
    return []


def _naechste_nummer(belegart: str) -> str:
    kreis = db.session.execute(
        select(Nummernkreis).where(Nummernkreis.belegart == belegart).with_for_update()
    ).scalar_one()
    nummer = formatiere_nummer(kreis.praefix, kreis.naechste_nummer, kreis.stellen)
    kreis.naechste_nummer += 1
    return nummer


def finalisiere(rechnung: Rechnung, nutzer_id: int) -> Rechnung:
    """Vergibt die Nummer, erzeugt das PDF/A, legt es ab und schreibt die Rechnung fest."""
    from app.services.pdf import rendere_rechnung

    sperre(rechnung)
    _pruefe_entwurf(rechnung)
    gewerbe = aktuelles_gewerbe()
    fehler = finalisierungsfehler(rechnung, gewerbe, regeln=False)
    if fehler:
        raise NichtFinalisierbar(fehler)

    rechnung.nummer = _naechste_nummer(rechnung.belegart)
    if rechnung.ist_rechnung:
        rechnung.faellig_am = faellig_am(rechnung.rechnungsdatum, rechnung.zahlungsziel_tage)
    elif rechnung.belegart == "angebot":
        rechnung.gueltig_bis = faellig_am(rechnung.rechnungsdatum, gewerbe.angebot_gueltig_tage)
        rechnung.qr_ueberweisung = False
    else:
        rechnung.qr_ueberweisung = False
    rechnung.absender = absender_daten(gewerbe)
    dokument = rendere_rechnung(rechnung, entwurf=False)
    if braucht_e_rechnung(rechnung, gewerbe):
        from app.services import erechnung_erzeugen

        try:
            xml = erechnung_erzeugen.erzeuge_xml(rechnung, rechnung.absender)
        except erechnung_erzeugen.ERechnungFehler as fehler:
            # Nummer und alles andere verwirft der Aufrufer mit dem Rollback
            raise NichtFinalisierbar(fehler.fehler) from fehler
        rechnung.xml_sha256 = ablage.speichere(xml)
        dokument = erechnung_erzeugen.einbetten(dokument, xml, rechnung.absender, rechnung)
    rechnung.pdf_sha256 = ablage.speichere(dokument)
    rechnung.finalisiert_am = datetime.now(UTC)
    rechnung.finalisiert_von = nutzer_id
    rechnung.status = "offen"
    protokolliere(
        f"{rechnung.belegart}_finalisiert",
        nutzer_id=nutzer_id,
        objekt_typ="rechnung",
        objekt_id=rechnung.id,
        details={
            "nummer": rechnung.nummer,
            "summe_cent": rechnung.summe_cent,
            "pdf_sha256": rechnung.pdf_sha256,
        },
    )
    db.session.commit()
    return rechnung


def pdf(rechnung: Rechnung) -> bytes:
    """Finalisiert: das abgelegte Original. Entwurf: Vorschau mit Wasserzeichen."""
    from app.services.pdf import rendere_rechnung

    if rechnung.ist_entwurf:
        return rendere_rechnung(rechnung, entwurf=True)
    return ablage.lies(rechnung.pdf_sha256)


def suche_rechnungen(filter: str = "alle", angebote: bool = False) -> list[Rechnung]:
    """Rechnungen samt Korrekturen, oder (angebote=True) nur Angebote."""
    if angebote:
        abfrage = select(Rechnung).where(Rechnung.belegart == "angebot")
    else:
        abfrage = select(Rechnung).where(Rechnung.belegart.in_(["rechnung", "korrektur"]))
    if filter == "entwuerfe":
        abfrage = abfrage.where(Rechnung.status == "entwurf")
    elif filter in ("offen", "ueberfaellig"):
        abfrage = abfrage.where(Rechnung.status.in_(["offen", "teilbezahlt"]))
        if not angebote:
            abfrage = abfrage.where(Rechnung.belegart == "rechnung")
        if filter == "ueberfaellig":
            spalte = Rechnung.gueltig_bis if angebote else Rechnung.faellig_am
            abfrage = abfrage.where(spalte < date.today())
    return list(
        db.session.execute(
            abfrage.order_by(Rechnung.rechnungsdatum.desc(), Rechnung.id.desc())
        ).scalars()
    )


# ---------- Angebote ----------


class AktionNichtMoeglich(ValueError):
    pass


def oeffne_angebot(angebot: Rechnung, nutzer_id: int) -> None:
    """Angenommen oder abgelehnt zurücknehmen, z. B. nach einem Fehlklick oder wenn der Kunde
    es sich anders überlegt."""
    if angebot.belegart != "angebot" or angebot.ist_entwurf or angebot.status == "offen":
        raise AktionNichtMoeglich("Dieses Angebot ist schon offen.")
    vorher = angebot.status
    angebot.status = "offen"
    protokolliere(
        "angebot_wieder_offen",
        nutzer_id=nutzer_id,
        objekt_typ="rechnung",
        objekt_id=angebot.id,
        details={"vorher": vorher},
    )
    db.session.commit()


def entscheide_angebot(angebot: Rechnung, angenommen: bool, nutzer_id: int) -> None:
    if angebot.belegart != "angebot" or angebot.ist_entwurf:
        raise AktionNichtMoeglich(
            "Nur finalisierte Angebote können angenommen oder abgelehnt werden."
        )
    angebot.status = "angenommen" if angenommen else "abgelehnt"
    protokolliere(
        f"angebot_{angebot.status}",
        nutzer_id=nutzer_id,
        objekt_typ="rechnung",
        objekt_id=angebot.id,
    )
    db.session.commit()


def rechnungen_zum_angebot(angebot: Rechnung) -> list[Rechnung]:
    """Rechnungen (auch Entwürfe), die aus dem Angebot entstanden sind, ohne stornierte."""
    return list(
        db.session.execute(
            select(Rechnung).where(
                Rechnung.belegart == "rechnung",
                Rechnung.bezug_id == angebot.id,
                Rechnung.status != "storniert",
            )
        ).scalars()
    )


def rechnung_aus_angebot(angebot: Rechnung, nutzer_id: int) -> Rechnung:
    """Neuer Rechnungsentwurf mit Kunde und Positionen des Angebots."""
    sperre(angebot)
    if angebot.belegart != "angebot" or angebot.ist_entwurf:
        raise AktionNichtMoeglich("Nur aus finalisierten Angeboten kann eine Rechnung entstehen.")
    if rechnungen_zum_angebot(angebot):
        raise AktionNichtMoeglich("Aus diesem Angebot gibt es schon eine Rechnung.")
    rechnung = neuer_entwurf(nutzer_id, "rechnung")
    for feld in (
        "kontakt_id",
        "empfaenger_name",
        "empfaenger_zusatz",
        "empfaenger_strasse",
        "empfaenger_plz",
        "empfaenger_ort",
        "empfaenger_land",
        "leistung_art",
        "leistung_von",
        "leistung_bis",
        # Das Angebot nennt das Zahlungsziel „der späteren Rechnung“
        "zahlungsziel_tage",
        "skonto_bp",
        "skonto_tage",
    ):
        setattr(rechnung, feld, getattr(angebot, feld))
    rechnung.bezug_id = angebot.id
    rechnung.positionen.clear()
    db.session.flush()
    for p in angebot.positionen:
        rechnung.positionen.append(_kopie(p))
    rechnung.summe_cent = angebot.summe_cent
    if angebot.status == "offen":
        angebot.status = "angenommen"
    protokolliere(
        "rechnung_aus_angebot",
        nutzer_id=nutzer_id,
        objekt_typ="rechnung",
        objekt_id=rechnung.id,
        details={"angebot": angebot.nummer},
    )
    db.session.commit()
    return rechnung


KOPIERBAR = ("rechnung", "angebot")


def kopiere_beleg(quelle: Rechnung, nutzer_id: int) -> Rechnung:
    """Neuer Entwurf gleicher Art mit Kunde, Texten und Positionen der Vorlage. Nummer, Datum,
    Leistungszeitraum, Zahlungen und Bezüge gehören zur alten Rechnung und kommen nicht mit.
    Die Anschrift kommt frisch aus dem Kontakt, falls die Vorlage einen hat."""
    if quelle.belegart not in KOPIERBAR:
        raise AktionNichtMoeglich("Kopieren lassen sich nur Rechnungen und Angebote.")
    kontakt = db.session.get(Kontakt, quelle.kontakt_id) if quelle.kontakt_id else None
    if kontakt is not None and kontakt.archiviert:
        kontakt = None
    kopie = neuer_entwurf(nutzer_id, quelle.belegart, kontakt=kontakt)
    if kontakt is None:
        for feld in (
            "empfaenger_name",
            "empfaenger_zusatz",
            "empfaenger_strasse",
            "empfaenger_plz",
            "empfaenger_ort",
            "empfaenger_land",
        ):
            setattr(kopie, feld, getattr(quelle, feld))
    for feld in (
        "ausgangsbeleg",
        "titel",
        "einleitung",
        "nachbemerkung",
        "hinweis_steuerbefreiung",
        "zahlungsziel_tage",
        "skonto_bp",
        "skonto_tage",
    ):
        setattr(kopie, feld, getattr(quelle, feld))
    # Den QR-Code nur übernehmen, wenn es noch eine Bankverbindung gibt
    kopie.qr_ueberweisung = quelle.qr_ueberweisung and kopie.qr_ueberweisung
    kopie.positionen.clear()
    db.session.flush()
    for p in quelle.positionen:
        kopie.positionen.append(_kopie(p))
    kopie.summe_cent = quelle.summe_cent
    protokolliere(
        "beleg_kopiert",
        nutzer_id=nutzer_id,
        objekt_typ="rechnung",
        objekt_id=kopie.id,
        details={"vorlage": quelle.nummer or f"Entwurf {quelle.id}"},
    )
    db.session.commit()
    return kopie


def _kopie(p: Rechnungsposition, faktor: int = 1) -> Rechnungsposition:
    return Rechnungsposition(
        position=p.position,
        typ=p.typ,
        artikel_id=p.artikel_id,
        bezeichnung=p.bezeichnung,
        beschreibung=p.beschreibung,
        menge_tausendstel=p.menge_tausendstel,
        einheit=p.einheit,
        einzelpreis_cent=faktor * p.einzelpreis_cent,
        rabatt_bp=p.rabatt_bp,
        betrag_cent=faktor * p.betrag_cent,
    )


# ---------- Rechnungskorrektur ----------


def storniere_rechnung(rechnung: Rechnung, nutzer_id: int) -> Rechnung:
    """Vollstorno per Rechnungskorrektur. Die Originalrechnung bleibt unverändert erhalten."""
    sperre(rechnung)
    if not rechnung.ist_rechnung or rechnung.ist_entwurf:
        raise AktionNichtMoeglich("Nur finalisierte Rechnungen können storniert werden.")
    vorhanden = db.session.execute(
        select(Rechnung.id).where(
            Rechnung.bezug_id == rechnung.id, Rechnung.belegart == "korrektur"
        )
    ).first()
    if rechnung.status == "storniert" or vorhanden:
        raise AktionNichtMoeglich("Diese Rechnung ist bereits storniert.")
    if rechnung.bezahlt_cent != 0:
        raise AktionNichtMoeglich(
            "Auf diese Rechnung ist schon Geld eingegangen. Bitte zuerst die Zahlung "
            "rückgängig machen oder die Rückzahlung erfassen."
        )
    korrektur = neuer_entwurf(nutzer_id, "korrektur", bezug_id=rechnung.id)
    for feld in (
        "kontakt_id",
        "empfaenger_name",
        "empfaenger_zusatz",
        "empfaenger_strasse",
        "empfaenger_plz",
        "empfaenger_ort",
        "empfaenger_land",
        "leistung_art",
        "leistung_von",
        "leistung_bis",
        "hinweis_steuerbefreiung",
    ):
        setattr(korrektur, feld, getattr(rechnung, feld))
    korrektur.bezug_id = rechnung.id
    korrektur.einleitung = (
        f"Hiermit stornieren wir die Rechnung {rechnung.nummer} vom "
        f"{rechnung.rechnungsdatum.strftime('%d.%m.%Y')} vollständig."
    )
    korrektur.nachbemerkung = None
    korrektur.positionen.clear()
    db.session.flush()
    for p in rechnung.positionen:
        korrektur.positionen.append(_kopie(p, faktor=-1))
    korrektur.summe_cent = -rechnung.summe_cent
    db.session.flush()
    finalisiere(korrektur, nutzer_id)
    rechnung.status = "storniert"
    protokolliere(
        "rechnung_storniert",
        nutzer_id=nutzer_id,
        objekt_typ="rechnung",
        objekt_id=rechnung.id,
        details={"korrektur": korrektur.nummer},
    )
    db.session.commit()
    return korrektur


# ---------- Lieferschein ----------


def lieferscheine_zu(rechnung: Rechnung) -> list[Rechnung]:
    return list(
        db.session.execute(
            select(Rechnung)
            .where(Rechnung.belegart == "lieferschein", Rechnung.bezug_id == rechnung.id)
            .order_by(Rechnung.id)
        ).scalars()
    )


def lieferschein_aus_rechnung(rechnung: Rechnung, nutzer_id: int) -> Rechnung:
    """Lieferschein mit den Positionen der Rechnung, ohne Preise. Wird sofort finalisiert."""
    sperre(rechnung)
    if not rechnung.ist_rechnung or rechnung.ist_entwurf:
        raise AktionNichtMoeglich(
            "Nur aus finalisierten Rechnungen kann ein Lieferschein entstehen."
        )
    if rechnung.status == "storniert":
        raise AktionNichtMoeglich("Zu einer stornierten Rechnung gibt es keinen Lieferschein.")
    if lieferscheine_zu(rechnung):
        raise AktionNichtMoeglich("Zu dieser Rechnung gibt es schon einen Lieferschein.")
    lieferschein = neuer_entwurf(nutzer_id, "lieferschein", bezug_id=rechnung.id)
    for feld in (
        "kontakt_id",
        "empfaenger_name",
        "empfaenger_zusatz",
        "empfaenger_strasse",
        "empfaenger_plz",
        "empfaenger_ort",
        "empfaenger_land",
        "leistung_art",
        "leistung_von",
        "leistung_bis",
        "hinweis_steuerbefreiung",
    ):
        setattr(lieferschein, feld, getattr(rechnung, feld))
    kunde = rechnung.kontakt
    if kunde is not None and kunde.hat_lieferadresse:
        lieferschein.empfaenger_name = kunde.liefer_name or rechnung.empfaenger_name
        for feld in ("zusatz", "strasse", "plz", "ort", "land"):
            setattr(lieferschein, f"empfaenger_{feld}", getattr(kunde, f"liefer_{feld}"))
    lieferschein.einleitung = None
    lieferschein.nachbemerkung = None
    lieferschein.positionen.clear()
    db.session.flush()
    for p in rechnung.positionen:
        kopie = _kopie(p, faktor=0)
        kopie.rabatt_bp = 0
        lieferschein.positionen.append(kopie)
    lieferschein.summe_cent = 0
    db.session.flush()
    return finalisiere(lieferschein, nutzer_id)


# ---------- Zusammenhang der Belege ----------

_REIHENFOLGE = {"rechnung": 0, "lieferschein": 1, "korrektur": 2}


def belegkette(aktuell: "Rechnung | Mahnung") -> list[dict]:  # noqa: F821
    """Alle zusammengehörigen Belege als Baum (Angebot → Rechnung → Lieferschein, Korrektur,
    Mahnungen), flach mit Einrückung. Der aktuelle Beleg ist markiert."""
    from app.models import Mahnung

    ausgang = aktuell.rechnung if isinstance(aktuell, Mahnung) else aktuell
    wurzel = ausgang
    while wurzel.bezug is not None:
        wurzel = wurzel.bezug
    eintraege: list[dict] = []

    def gehe(knoten: Rechnung, tiefe: int) -> None:
        eintraege.append(
            {"tiefe": tiefe, "beleg": knoten, "mahnung": None, "aktuell": knoten is aktuell}
        )
        for m in knoten.mahnungen:
            eintraege.append(
                {"tiefe": tiefe + 1, "beleg": knoten, "mahnung": m, "aktuell": m is aktuell}
            )
        kinder = db.session.execute(
            select(Rechnung).where(Rechnung.bezug_id == knoten.id).order_by(Rechnung.id)
        ).scalars()
        for kind in sorted(kinder, key=lambda k: _REIHENFOLGE.get(k.belegart, 9)):
            gehe(kind, tiefe + 1)

    gehe(wurzel, 0)
    return eintraege
