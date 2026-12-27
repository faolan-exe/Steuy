import io
import zipfile

import pytest
from sqlalchemy import select

from app.domain.datev_archiv import ArchivUngueltig, bewirtung_prozent, lies_archiv
from app.models import Beleg, Buchung, Kontakt
from app.services.archivimport import importiere_archiv
from tests.test_belege import text_pdf


@pytest.fixture(autouse=True)
def app_kontext(app, session):
    with app.app_context():
        yield


DOC = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<archive xmlns="http://xml.datev.de/bedi/tps/document/v05.0" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><content>{docs}</content></archive>'
)
DOKUMENT = (
    '<document guid="{g}"><extension datafile="{g}.xml" xsi:type="{typ}"/>'
    '<extension xsi:type="File" name="{g}.pdf"/></document>'
)
LEDGER = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<LedgerImport xmlns="http://xml.datev.de/bedi/tps/ledger/v050"><consolidate>{zeilen}'
    "</consolidate></LedgerImport>"
)
ZEILE = (
    "<{tag}><date>{datum}</date><amount>{betrag}</amount><accountNo>{konto}</accountNo>"
    "<tax>0.00</tax><information>{info}</information><invoiceId>{nr}</invoiceId>"
    "<partyId>{partei}</partyId><accountName>{kontoname}</accountName>"
    "<dueDate>2025-12-27</dueDate><{rolle}Name>{name}</{rolle}Name>"
    "<{rolle}City>Leipzig</{rolle}City></{tag}>"
)


def beleg(
    nr, betrag, art="ausgabe", konto="6837", datum="2025-03-01", name="Muster Verlag", teile=None
):
    ausgang = art == "einnahme"
    zeilen = teile or [(betrag, konto, "Konto")]
    return {
        "g": f"guid-{nr}-{betrag}",
        "typ": "accountsReceivableLedger" if ausgang else "accountsPayableLedger",
        "xml": LEDGER.format(
            zeilen="".join(
                ZEILE.format(
                    tag="accountsReceivableLedger" if ausgang else "accountsPayableLedger",
                    datum=datum,
                    betrag=b,
                    konto=k,
                    kontoname=kn,
                    info="Info",
                    nr=nr,
                    partei=70001,
                    rolle="customer" if ausgang else "supplier",
                    name=name,
                )
                for b, k, kn in zeilen
            )
        ),
        "pdf": text_pdf(f"Beleg {nr} {betrag}"),
    }


def archiv(*belege, ohne_verzeichnis=False):
    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w") as z:
        if not ohne_verzeichnis:
            z.writestr(
                "document.xml",
                DOC.format(docs="".join(DOKUMENT.format(g=b["g"], typ=b["typ"]) for b in belege)),
            )
        for b in belege:
            z.writestr(f"{b['g']}.xml", b["xml"])
            z.writestr(f"{b['g']}.pdf", b["pdf"])
    return puffer.getvalue()


def test_lesen_und_bewirtung():
    teile = [("47.25", "6640", "Bewirtungskosten"), ("20.25", "6644", "Nicht abzugsfähig")]
    eintraege, probleme = lies_archiv(archiv(beleg("B1", "67.50", teile=teile)))
    assert probleme == []
    assert eintraege[0].gesamt_cent == 6750
    assert bewirtung_prozent(eintraege[0]) == 70


def test_import_legt_offene_buchungen_an(admin, session):
    ergebnis = importiere_archiv(
        archiv(
            beleg("A1", "119.00"),
            beleg("A2", "50.00", art="einnahme", konto="4185", name="Muster Cafe"),
            beleg("A3", "10.00", konto="9999"),
            beleg("A4", "-5.00"),
        ),
        admin.id,
    )
    assert (ergebnis.festgeschrieben, ergebnis.entwuerfe) == (2, 1)
    assert len(ergebnis.gutschriften) == 1
    buchungen = {b.belegnummer: b for b in session.execute(select(Buchung)).scalars()}
    assert buchungen["A1"].status == "festgeschrieben"
    assert buchungen["A1"].zahlstatus == "offen"
    assert buchungen["A1"].zahlungen == []
    assert buchungen["A1"].betrag_cent == 11900
    assert buchungen["A1"].kategorie.name == "Software und Abos"
    assert buchungen["A2"].art == "einnahme"
    assert buchungen["A3"].status == "entwurf" and buchungen["A3"].kategorie_id is None
    assert "A4" not in buchungen
    from app.services.zahlungen import zu_pruefen

    offen = zu_pruefen()
    assert [b.belegnummer for b in offen["offene_einnahmen"]] == ["A2"]
    assert {b.belegnummer for b in offen["offene_ausgaben"]} == {"A1"}
    assert all(b.beleg_id for b in buchungen.values())
    # Ein Kontakt je Name, nicht je Beleg
    namen = [k.firmenname for k in session.execute(select(Kontakt)).scalars()]
    assert sorted(namen) == ["Muster Cafe", "Muster Verlag"]


def test_storno_aus_lexware_storniert_das_original(admin, session):
    daten = archiv(
        beleg("RE1", "-350.00", art="einnahme", konto="4185", name="Muster Cafe"),
        beleg("RE1", "350.00", art="einnahme", konto="4185", name="Muster Cafe"),
        beleg("RE2", "20.00", art="einnahme", konto="4185", name="Muster Cafe"),
    )
    vorschau = importiere_archiv(daten, admin.id, pruefen=True)
    assert (vorschau.storniert, vorschau.gutschriften) == (1, [])
    ergebnis = importiere_archiv(daten, admin.id)
    assert (ergebnis.festgeschrieben, ergebnis.storniert, ergebnis.gutschriften) == (2, 1, [])
    buchungen = list(session.execute(select(Buchung)).scalars())
    original = next(b for b in buchungen if b.belegnummer == "RE1" and b.betrag_cent > 0)
    assert original.storniert
    assert sum(b.betrag_cent for b in buchungen if b.belegnummer == "RE1") == 0
    # Wiederholung ändert nichts
    nochmal = importiere_archiv(daten, admin.id)
    assert nochmal.neu == 0 and nochmal.storniert == 0
    assert len(session.execute(select(Buchung)).all()) == 3


def test_stornierter_entwurf_wird_nicht_uebernommen(admin, session):
    daten = archiv(beleg("E1", "-9.00", konto="9999"), beleg("E1", "9.00", konto="9999"))
    ergebnis = importiere_archiv(daten, admin.id)
    assert (ergebnis.neu, ergebnis.gutschriften, len(ergebnis.uebersprungen)) == (0, [], 2)
    assert session.execute(select(Buchung)).first() is None


def test_bewirtung_wie_in_lexware_mit_anteil(admin, session):
    teile = [("47.25", "6640", "Bewirtungskosten"), ("20.25", "6644", "Nicht abzugsfähig")]
    ergebnis = importiere_archiv(archiv(beleg("B1", "67.50", teile=teile)), admin.id)
    assert (ergebnis.festgeschrieben, ergebnis.entwuerfe) == (1, 0)
    assert "Bewirtung, 70 %" in ergebnis.hinweise[0]
    buchung = session.execute(select(Buchung)).scalar_one()
    assert (buchung.betrag_cent, buchung.betrieblich_prozent) == (6750, 70)
    assert buchung.kategorie.name == "Sonstige Ausgaben"


def test_bewirtung_mit_krummem_anteil_bleibt_entwurf(admin, session):
    teile = [("10.00", "6640", "Bewirtungskosten"), ("3.33", "6644", "Nicht abzugsfähig")]
    ergebnis = importiere_archiv(archiv(beleg("B2", "13.33", teile=teile)), admin.id)
    assert ergebnis.entwuerfe == 1


def test_werkzeuge_wie_in_lexware_mit_hinweis_ueber_gwg_grenze(admin, session):
    ergebnis = importiere_archiv(
        archiv(beleg("W1", "120.00", konto="6845"), beleg("W2", "1200.00", konto="6845")),
        admin.id,
    )
    assert ergebnis.festgeschrieben == 2
    assert len(ergebnis.hinweise) == 1 and "W2" in ergebnis.hinweise[0]
    assert "abgeschrieben" in ergebnis.hinweise[0]


def test_zwei_lexware_belege_mit_derselben_pdf(admin, session):
    """Lexware kann denselben Beleg zweimal führen (zwei Lieferanten, gleiche Nummer und PDF).
    Beide kommen herein wie in Lexware, der zweite ohne PDF-Verknüpfung und mit Hinweis."""
    erster = beleg("D1", "123.45", konto="5200", name="Muster Elektro")
    zweiter = beleg("D1", "123.45", konto="5200", name="Muster Technik")
    zweiter["g"], zweiter["pdf"] = "guid-zweiter", erster["pdf"]
    ergebnis = importiere_archiv(archiv(erster, zweiter), admin.id)
    assert ergebnis.festgeschrieben == 2
    assert "doppelt gebucht" in ergebnis.hinweise[0]
    buchungen = list(session.execute(select(Buchung).order_by(Buchung.id)).scalars())
    assert [b.partner for b in buchungen] == ["Muster Elektro", "Muster Technik"]
    assert buchungen[0].beleg_id and buchungen[1].beleg_id is None
    # Wiederholt: nichts doppelt
    assert importiere_archiv(archiv(erster, zweiter), admin.id).neu == 0


def test_vorschau_speichert_nichts(admin, session):
    ergebnis = importiere_archiv(archiv(beleg("A1", "119.00")), admin.id, pruefen=True)
    assert ergebnis.festgeschrieben == 1 and ergebnis.kontakte_neu == 1
    assert session.execute(select(Buchung)).first() is None
    assert session.execute(select(Beleg)).first() is None
    assert session.execute(select(Kontakt)).first() is None


def test_zweiter_import_und_ueberlappung_ohne_doppelte(admin, session):
    daten = archiv(beleg("A1", "119.00"), beleg("A2", "20.00"))
    importiere_archiv(daten, admin.id)
    nochmal = importiere_archiv(daten, admin.id)
    assert nochmal.neu == 0 and len(nochmal.uebersprungen) == 2
    assert len(session.execute(select(Buchung)).all()) == 2
    # Monatsexport mit gleichem Beleg in einer zweiten Datei desselben Laufs
    bekannt: set = set()
    a = importiere_archiv(archiv(beleg("N1", "5.00")), admin.id, bekannt=bekannt)
    b = importiere_archiv(archiv(beleg("N1", "5.00")), admin.id, bekannt=bekannt)
    assert (a.neu, b.neu, len(b.uebersprungen)) == (1, 0, 1)


def test_kaputtes_archiv(admin):
    assert "keine ZIP" in importiere_archiv(b"nope", admin.id).probleme[0]
    assert (
        "document.xml fehlt"
        in importiere_archiv(archiv(beleg("A1", "1.00"), ohne_verzeichnis=True), admin.id).probleme[
            0
        ]
    )
    with pytest.raises(ArchivUngueltig):
        lies_archiv(b"PK\x05\x06" + b"\0" * 18 + b"x")


def test_oberflaeche_vorschau_dann_import(angemeldet, session):
    daten = archiv(beleg("A1", "119.00"))
    antwort = angemeldet.post(
        "/import/archiv",
        data={"dateien": (io.BytesIO(daten), "export.zip")},
        content_type="multipart/form-data",
    )
    seite = antwort.get_data(as_text=True)
    assert "würden angelegt" in seite
    assert session.execute(select(Buchung)).first() is None
    token = seite.split('name="token" value="')[1].split('"')[0]
    antwort = angemeldet.post("/import/archiv", data={"token": token, "aktion": "importieren"})
    assert "Buchungen angelegt" in antwort.get_data(as_text=True)
    assert len(session.execute(select(Buchung)).all()) == 1


def test_nur_mit_recht_buchen(client, admin, session):
    from tests.conftest import ADMIN_PASSWORT, neuer_nutzer

    neuer_nutzer(session, "mitarbeiter@x.example", "mitarbeiter")
    client.post("/anmelden", data={"email": "mitarbeiter@x.example", "passwort": ADMIN_PASSWORT})
    assert client.get("/import/archiv").status_code == 403


def test_import_export_seite_mit_anleitung(angemeldet):
    seite = angemeldet.get("/einstellungen/import-export").get_data(as_text=True)
    assert "Anleitung: Umzug von Lexware Office" in seite
    assert "Belegarchiv importieren" in seite
    assert "Gesamtexport herunterladen" in seite
    assert ">Import/Export</a>" in angemeldet.get("/einstellungen/firma").get_data(as_text=True)


def test_import_export_braucht_einstellungsrecht(client, admin, session):
    from tests.conftest import ADMIN_PASSWORT, neuer_nutzer

    neuer_nutzer(session, "mitarbeiter@x.example", "mitarbeiter")
    client.post("/anmelden", data={"email": "mitarbeiter@x.example", "passwort": ADMIN_PASSWORT})
    assert client.get("/einstellungen/import-export").status_code == 403


KOPF = (
    "RG-Datum;RG-Nr.;Steuer;Steuerbetrag;Gesamtbetrag;Währung;Kategorie;bezahlt am;"
    "Lieferantennummer;Firmenname\n"
)


def liste(*zeilen):
    text = KOPF + "".join(
        f"{d};{nr};Keine;0,00;{betrag};EUR;Waren;{bezahlt};70001;Muster Verlag\n"
        for d, nr, betrag, bezahlt in zeilen
    )
    return ("\ufeff" + text).encode("utf-8")


def test_zahlungen_aus_liste(admin, session):
    from app.services.archivimport import uebernehme_zahlungen

    importiere_archiv(
        archiv(
            beleg("Z1", "119.00", datum="2025-03-01"),
            beleg("Z2", "20.00", datum="2025-03-02"),
            beleg("Z3", "30.00", datum="2025-03-03"),
        ),
        admin.id,
    )
    csv = liste(
        ("01.03.2025", "Z1", "119,00", "15.03.2025"),
        ("02.03.2025", "Z2-", "20,00", "16.03.2025"),  # Nummer anders geschrieben, Rest eindeutig
        ("09.09.2025", "X9", "1,00", "10.09.2025"),  # gibt es nicht
    )
    vorschau = uebernehme_zahlungen(csv, admin.id, pruefen=True)
    assert (vorschau.erfasst, len(vorschau.ohne_treffer)) == (2, 1)
    assert all(b.zahlungen == [] for b in session.execute(select(Buchung)).scalars())
    ergebnis = uebernehme_zahlungen(csv, admin.id)
    assert (ergebnis.erfasst, len(ergebnis.ohne_treffer)) == (2, 1)
    stand = {b.belegnummer: b for b in session.execute(select(Buchung)).scalars()}
    assert stand["Z1"].zahlstatus == "bezahlt"
    assert stand["Z1"].zahlungen[0].datum.isoformat() == "2025-03-15"
    assert stand["Z2"].zahlstatus == "bezahlt"
    assert stand["Z3"].zahlstatus == "offen"
    # Wiederholung ändert nichts
    nochmal = uebernehme_zahlungen(csv, admin.id)
    assert nochmal.erfasst == 0


def test_zahlung_zu_entwurf_wird_gemeldet(admin, session):
    from app.services.archivimport import uebernehme_zahlungen

    importiere_archiv(archiv(beleg("D1", "10.00", konto="9999", datum="2025-03-01")), admin.id)
    ergebnis = uebernehme_zahlungen(liste(("01.03.2025", "D1", "10,00", "05.03.2025")), admin.id)
    assert (ergebnis.erfasst, len(ergebnis.entwuerfe), ergebnis.ohne_treffer) == (0, 1, [])


def test_zahlungsliste_mehrdeutig_und_ungueltig(admin, session):
    from app.services.archivimport import ist_zahlungsliste, uebernehme_zahlungen

    importiere_archiv(archiv(beleg("M1", "10.00", datum="2025-03-01")), admin.id)
    zwei = liste(
        ("01.03.2025", "M1", "10,00", "05.03.2025"), ("01.03.2025", "M1", "10,00", "06.03.2025")
    )
    assert len(uebernehme_zahlungen(zwei, admin.id).mehrdeutig) == 2
    assert not ist_zahlungsliste(b"a;b\n1;2\n")
    zukunft = liste(("01.03.2025", "M1", "10,00", "01.01.2099"))
    ergebnis = uebernehme_zahlungen(zukunft, admin.id)
    assert ergebnis.erfasst == 0 and "Zukunft" in ergebnis.probleme[0]


def test_oberflaeche_archiv_und_liste_zusammen(angemeldet, session):
    import io
    import zipfile

    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w") as z:
        z.writestr("Export_RE.csv", liste(("01.03.2025", "U1", "119,00", "15.03.2025")))
    antwort = angemeldet.post(
        "/import/archiv",
        data={
            "dateien": [
                (io.BytesIO(puffer.getvalue()), "CSV-Export.zip"),
                (io.BytesIO(archiv(beleg("U1", "119.00", datum="2025-03-01"))), "archiv.zip"),
            ]
        },
        content_type="multipart/form-data",
    )
    seite = antwort.get_data(as_text=True)
    assert "Zahlungen würden erfasst" in seite and "Buchungen würden angelegt" in seite
    token = seite.split('name="token" value="')[1].split('"')[0]
    angemeldet.post("/import/archiv", data={"token": token, "aktion": "importieren"})
    buchung = session.execute(select(Buchung)).scalar_one()
    assert buchung.zahlstatus == "bezahlt"


KOPF_AUSGANG = (
    "RG-Datum;Liefer-Datum;RG-Nr.;Steuer;Steuerbetrag;Gesamtbetrag;Währung;Kategorie;"
    "bezahlt am;Fällig;Kundenummer;Firmenname\n"
)


def ausgangsliste(*zeilen):
    text = KOPF_AUSGANG + "".join(
        f"{d};{d};{nr};Keine;0,00;{betrag};EUR;Erlöse;{bezahlt};{d};10000;Muster Cafe\n"
        for d, nr, betrag, bezahlt in zeilen
    )
    return ("\ufeff" + text).encode("utf-8")


def test_zahlungen_der_einnahmen_aus_ausgangsliste(admin, session):
    import io
    import zipfile

    from app.services.archivimport import (
        uebernehme_zahlungen,
        zahlungslisten_im_zip,
    )

    importiere_archiv(
        archiv(
            beleg("RE5", "400.00", art="einnahme", konto="4185", datum="2026-01-05"),
            beleg("RE6", "50.00", art="einnahme", konto="4185", datum="2026-01-06"),
            beleg("EK1", "9.00", datum="2026-01-05"),
        ),
        admin.id,
    )
    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w") as z:
        z.writestr("Export_RA.csv", ausgangsliste(("05.01.2026", "RE5", "400,00", "10.01.2026")))
        z.writestr("Export_RE.csv", liste(("05.01.2026", "EK1", "9,00", "07.01.2026")))
        z.writestr("Notiz.txt", "x")
    listen = zahlungslisten_im_zip(puffer.getvalue())
    assert len(listen) == 2
    ergebnisse = [uebernehme_zahlungen(daten, admin.id) for daten in listen]
    assert [(e.liste, e.erfasst) for e in ergebnisse] == [("Einnahmen", 1), ("Ausgaben", 1)]
    stand = {b.belegnummer: b.zahlstatus for b in session.execute(select(Buchung)).scalars()}
    assert stand == {"RE5": "bezahlt", "RE6": "offen", "EK1": "bezahlt"}


# ---------- Stand nach dem Import ----------


def test_nach_dem_import_offene_jahre_und_nummernkreis(angemeldet, admin, session):
    from app.models import Nummernkreis
    from app.services.archivimport import stand_nach_import
    from app.services.rechnungseinstellungen import NummerSchonVergeben, uebernimm_naechste_nummer

    importiere_archiv(
        archiv(
            beleg("RE0128", "100.00", "einnahme", "4185", "2024-03-01"),
            beleg("RE0130", "50.00", "einnahme", "4185", "2025-03-01"),
            beleg("ANDERS7", "20.00", "einnahme", "4185", "2025-04-01"),
        ),
        admin.id,
    )
    nachher = stand_nach_import()
    assert nachher.offen == {2024: {"einnahme": 1}, 2025: {"einnahme": 2}}
    assert nachher.hoechste_nummer == "RE0130" and nachher.naechste_nummer == 131
    antwort = angemeldet.post("/import/nummernkreis", data={"naechste": "131", "stellen": "4"})
    assert antwort.status_code == 302
    assert session.get(Nummernkreis, "rechnung").naechste_nummer == 131
    with pytest.raises(NummerSchonVergeben):  # nie rückwärts
        uebernimm_naechste_nummer(100, 4, admin.id)
    assert stand_nach_import().naechste_nummer is None  # danach kein Vorschlag mehr


# ---------- Zahlungen aus dem Lexware-Journal (Betriebsprüferexport) ----------

KONTENPLAN = (
    '"KONTO_NR";"KONTO_BEZ";"KONTO_TYP";"KONTO_GRP";"KONTO_ART"\r\n'
    '"1486";"Verrechnungskonto EÜR";"Aktiva";"Finanzkonto";"Bilanz"\r\n'
    '"4185";"Erlöse";"Ertrag";"Einnahmen";"GuV"\r\n'
    '"6837";"Lizenzen";"Aufwand";"Ausgaben";"GuV"\r\n'
    '"10001";"Muster Cafe";"Aktiva";"Debitor";"Debitor"\r\n'
    '"10002";"Muster Bar";"Aktiva";"Debitor";"Debitor"\r\n'
    '"70001";"Muster Verlag";"Passiva";"Kreditor";"Kreditor"\r\n'
)
JOURNAL_KOPF = (
    "BUCHUNG_ID;JOURNAL_NR;BUJA;KONTO_NR;KONTO_BEZ;BU_DAT;LEISTUNG_DAT;BELEG_DAT;FESTSCHR_DAT;"
    "BELEG_NR;GKTO_NR;GKTO_BEZ;BU_TEXT;SOLL;HABEN;UST_SATZ;UST;VOST;UST_KTO;VOST_KTO;UST_ID;"
    "ERSTELLER;EB_SCHL;BELEGVERZEICHNIS;BELEGVERLINKUNG;WAEHRUNG\r\n"
)
NAMEN = {
    "1486": "Verrechnungskonto EÜR",
    "4185": "Erlöse",
    "6837": "Lizenzen",
    "10001": "Muster Cafe",
    "10002": "Muster Bar",
    "70001": "Muster Verlag",
}


def journal(*buchungen):
    """buchungen: (Soll-Konto, Haben-Konto, Betrag, Buchungsdatum, Belegdatum, Belegnummer)"""
    zeilen = [
        f'"x{i}";"{i}";"2025";"{soll}";"{NAMEN[soll]}";"{bu}";"";"{bel}";"";"{nr}";"{haben}";'
        f'"{NAMEN[haben]}";"Text";"{betrag}";"{betrag}";"";"";"";"";"";"";"Test";"";"";"";"EUR"'
        for i, (soll, haben, betrag, bu, bel, nr) in enumerate(buchungen, start=1)
    ]
    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w") as z:
        z.writestr("Export_Kontenplan.csv", KONTENPLAN.encode("utf-8-sig"))
        z.writestr(
            "Export_Journal.csv", (JOURNAL_KOPF + "\r\n".join(zeilen) + "\r\n").encode("utf-8-sig")
        )
        z.writestr("index.xml", "<DataSet/>")
    return puffer.getvalue()


def _zahlungen(session):
    from app.models import Zahlung

    return sorted(
        (z.buchung.belegnummer, f"{z.datum:%d.%m.%Y}", z.betrag_cent)
        for z in session.execute(select(Zahlung).where(Zahlung.buchung_id.is_not(None))).scalars()
    )


def test_journal_lesen_mit_storno_einer_zahlung():
    from app.domain.lexware_journal import ist_journal, lies_zahlungen

    daten = journal(
        ("10001", "4185", "50,00", "01.03.2025", "01.03.2025", "A2"),  # Rechnung, keine Zahlung
        ("1486", "10001", "50,00", "10.03.2025", "10.03.2025", "A2"),
        ("1486", "10001", "30,00", "11.03.2025", "11.03.2025", "A9"),
        ("1486", "10001", "-30,00", "12.03.2025", "11.03.2025", "A9"),  # storniert
        ("70001", "1486", "1.119,00", "05.03.2025", "05.03.2025", "A1"),
        ("10001", "1486", "5,00", "06.03.2025", "06.03.2025", "A2"),  # Rückzahlung
    )
    assert ist_journal(daten) and not ist_journal(archiv(beleg("A1", "1.00")))
    zahlungen, probleme = lies_zahlungen(daten)
    assert [(z.art, z.belegnummer, z.betrag_cent, f"{z.datum:%d.%m.}") for z in zahlungen] == [
        ("einnahme", "A2", 5000, "10.03."),
        ("ausgabe", "A1", 111900, "05.03."),
    ]
    assert len(probleme) == 1 and "Rückzahlung" in probleme[0]


def test_zahlungen_aus_dem_journal_bis_auf_den_cent(admin, session):
    """Teilzahlungen, abweichende Schreibweise der Nummer, zwei Belege mit gleicher Nummer und eine
    bezahlte Rechnung aus dem Vorjahr: Die Summen müssen genau stimmen."""
    from app.services.archivimport import uebernehme_journal
    from app.services.euer import berechne

    teile = [("14.07", "6640", "Bewirtungskosten"), ("6.03", "6644", "Nicht abzugsfähig")]
    belege = archiv(
        beleg("A1", "119.00"),
        beleg("4711/Seite-1", "88.00", konto="5200"),
        beleg("B1", "20.10", teile=teile),
        beleg("A2", "50.00", art="einnahme", konto="4185", name="Muster Cafe", datum="2025-03-01"),
        beleg("A3", "12.34"),  # bleibt offen wie in Lexware
    )
    zahlungen = journal(
        ("70001", "1486", "119,00", "05.03.2025", "05.03.2025", "A1"),
        ("70001", "1486", "88,00", "29.07.2025", "29.07.2025", "4711/Seite 1"),
        ("70001", "1486", "10,05", "29.07.2025", "29.07.2025", "B1"),
        ("70001", "1486", "10,05", "30.07.2025", "30.07.2025", "B1"),
        ("1486", "10001", "50,00", "10.03.2025", "10.03.2025", "A2"),
        ("1486", "10002", "199,00", "08.01.2025", "18.12.2024", "RE0042"),  # Vorjahr
    )
    bekannt: set = set()
    importiere_archiv(belege, admin.id, pruefen=True, bekannt=bekannt)
    vorschau = uebernehme_journal(zahlungen, admin.id, pruefen=True, bekannt=bekannt)
    assert (vorschau.erfasst, vorschau.ohne_treffer) == (6, [])
    assert _zahlungen(session) == []

    bekannt = set()
    importiere_archiv(belege, admin.id, bekannt=bekannt)
    ergebnis = uebernehme_journal(zahlungen, admin.id, bekannt=bekannt)
    assert (ergebnis.erfasst, ergebnis.ohne_treffer, ergebnis.probleme) == (6, [], [])
    assert ergebnis.vorjahr_angelegt == ["RE0042 (199,00 €)"]
    assert ergebnis.summen == {"einnahme": 24900, "ausgabe": 22710}
    assert _zahlungen(session) == [
        ("4711/Seite-1", "29.07.2025", 8800),
        ("A1", "05.03.2025", 11900),
        ("A2", "10.03.2025", 5000),
        ("B1", "29.07.2025", 1005),
        ("B1", "30.07.2025", 1005),
        ("RE0042", "08.01.2025", 19900),
    ]
    vorjahr = session.execute(select(Buchung).where(Buchung.belegnummer == "RE0042")).scalar_one()
    # Ohne Beleg-Export ist das Rechnungsdatum unbekannt: Das Journal nennt bei der Zahlung nur
    # deren eigenes Datum
    assert (vorjahr.art, f"{vorjahr.belegdatum:%d.%m.%Y}", vorjahr.zahlstatus) == (
        "einnahme",
        "08.01.2025",
        "bezahlt",
    )
    assert ergebnis.vorjahr_ohne_datum == ["RE0042"]
    assert vorjahr.kategorie.name == "Umsatzerlöse" and vorjahr.partner == "Muster Bar"
    # EÜR: Bewirtung mit 70 % über beide Teilzahlungen genau 14,07 € (nicht 7,04 + 7,04)
    euer = berechne(2025)
    assert euer.summe_einnahmen == 24900
    assert euer.summe_ausgaben == 11900 + 8800 + 1407

    # Wiederholung: nichts doppelt
    nochmal = uebernehme_journal(zahlungen, admin.id)
    assert (nochmal.erfasst, nochmal.schon_erfasst, nochmal.vorjahr_angelegt) == (0, 6, [])
    assert len(_zahlungen(session)) == 6


def test_journal_zahlung_zu_entwurf_und_ohne_beleg(admin, session):
    from app.services.archivimport import uebernehme_journal

    importiere_archiv(archiv(beleg("E1", "10.00", konto="9999")), admin.id)
    ergebnis = uebernehme_journal(
        journal(
            ("70001", "1486", "10,00", "05.03.2025", "05.03.2025", "E1"),
            ("70001", "1486", "99,00", "06.03.2025", "06.03.2025", "X1"),
        ),
        admin.id,
    )
    assert ergebnis.erfasst == 0
    assert ergebnis.entwuerfe == ["05.03.2025 E1"]
    assert "X1" in ergebnis.ohne_treffer[0]


def test_oberflaeche_journal_ersetzt_die_listen(angemeldet, session):
    daten = {
        "dateien": [
            (io.BytesIO(archiv(beleg("A1", "119.00"))), "DATEV-Export.zip"),
            (
                io.BytesIO(journal(("70001", "1486", "119,00", "05.03.2025", "05.03.2025", "A1"))),
                "Betriebsprueferexport.zip",
            ),
            (io.BytesIO(liste(("01.03.2025", "A1", "119,00", "01.04.2025"))), "CSV-Export.zip"),
        ]
    }
    seite = angemeldet.post(
        "/import/archiv", data=daten, content_type="multipart/form-data"
    ).get_data(as_text=True)
    assert "Buchungsjournal" in seite and "<strong>1</strong> Zahlungen würden erfasst" in seite
    assert "Nicht gebraucht" in seite
    token = seite.split('name="token" value="')[1].split('"')[0]
    angemeldet.post("/import/archiv", data={"token": token, "aktion": "importieren"})
    assert _zahlungen(session) == [("A1", "05.03.2025", 11900)]


def beleg_export(*dateien):
    """dateien: (Dateiname, Inhalt)"""
    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w") as z:
        for name, inhalt in dateien:
            z.writestr(name, inhalt)
    return puffer.getvalue()


def test_beleg_export_liefert_datum_und_pdf_der_vorjahresrechnung(admin, session):
    from app.domain.lexware_belege import BelegExport, ist_beleg_export
    from app.services.archivimport import uebernehme_journal

    pdf = text_pdf("Rechnung RE0042")
    export = beleg_export(
        ("2024-12-18_Einnahme_RE0042_Muster Bar.pdf", pdf),
        ("2025-03-05_Ausgabe_4711+Seite 1_Muster Verlag.pdf", text_pdf("x")),
    )
    assert ist_beleg_export(export) and not ist_beleg_export(archiv(beleg("A1", "1.00")))
    zahlung = journal(("1486", "10002", "199,00", "08.01.2025", "08.01.2025", "RE0042"))

    vorschau = uebernehme_journal(zahlung, admin.id, pruefen=True, belege=BelegExport([export]))
    assert vorschau.vorjahr_angelegt == ["RE0042 (199,00 €) vom 18.12.2024 mit PDF"]
    assert vorschau.vorjahr_ohne_datum == []

    uebernehme_journal(zahlung, admin.id, belege=BelegExport([export]))
    buchung = session.execute(select(Buchung)).scalar_one()
    assert f"{buchung.belegdatum:%d.%m.%Y}" == "18.12.2024"
    assert buchung.beleg is not None and buchung.zahlstatus == "bezahlt"


def test_ohne_beleg_export_zahlungsdatum_und_hinweis(admin, session):
    from app.services.archivimport import uebernehme_journal

    ergebnis = uebernehme_journal(
        journal(("1486", "10002", "199,00", "08.01.2025", "08.01.2025", "RE0042")), admin.id
    )
    assert ergebnis.vorjahr_ohne_datum == ["RE0042"]
    buchung = session.execute(select(Buchung)).scalar_one()
    assert f"{buchung.belegdatum:%d.%m.%Y}" == "08.01.2025" and buchung.beleg is None


# ---------- Präparierte Archive ----------


def test_viele_verweise_auf_dieselbe_pdf_teilen_sich_den_speicher():
    """Ein Archiv darf nicht mit vielen Verweisen auf ein PDF den Speicher vervielfachen."""
    vorlage = beleg("V1", "10.00")
    docs = "".join(
        f'<document guid="g{i}"><extension datafile="{vorlage["g"]}.xml" '
        f'xsi:type="{vorlage["typ"]}"/><extension xsi:type="File" name="gross.pdf"/></document>'
        for i in range(50)
    )
    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w") as z:
        z.writestr("document.xml", DOC.format(docs=docs))
        z.writestr(f"{vorlage['g']}.xml", vorlage["xml"])
        z.writestr("gross.pdf", vorlage["pdf"])
    eintraege, probleme = lies_archiv(puffer.getvalue())
    assert len(eintraege) == 50 and not probleme
    assert all(e.pdf is eintraege[0].pdf for e in eintraege)


def test_archiv_mit_zu_vielen_dateien_wird_abgelehnt(monkeypatch):
    from app.domain import datev_archiv

    monkeypatch.setattr(datev_archiv, "MAX_DATEIEN", 3)
    with pytest.raises(ArchivUngueltig, match="zu viele Dateien"):
        lies_archiv(archiv(beleg("A1", "1.00"), beleg("A2", "2.00")))


def test_nur_wenige_listen_aus_einem_zip(monkeypatch):
    from app.services import archivimport

    gelesen = []
    monkeypatch.setattr(archivimport, "ist_zahlungsliste", lambda d: gelesen.append(d) or False)
    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w") as z:
        for i in range(archivimport.MAX_LISTEN_IM_ZIP + 30):
            z.writestr(f"liste{i}.csv", "a;b\n1;2\n")
    assert archivimport.zahlungslisten_im_zip(puffer.getvalue()) == []
    assert len(gelesen) == archivimport.MAX_LISTEN_IM_ZIP


def test_zwischenspeicher_behaelt_nur_wenige_vorschauen(app, angemeldet):
    from pathlib import Path

    from app.web import importieren

    daten = archiv(beleg("Z1", "5.00"))
    for _ in range(importieren.ZWISCHENSPEICHER_MAX + 3):
        angemeldet.post(
            "/import/archiv",
            data={"dateien": (io.BytesIO(daten), "export.zip")},
            content_type="multipart/form-data",
        )
    ordner = Path(app.config["ABLAGE_VERZEICHNIS"]).parent / "archiv-upload"
    assert len([p for p in ordner.iterdir() if p.is_dir()]) <= importieren.ZWISCHENSPEICHER_MAX
