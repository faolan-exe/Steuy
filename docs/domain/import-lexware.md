# Import des Belegarchivs aus Lexware (DATEV-Format)

Seite: `/import/archiv`. Eingelesen wird das ZIP „DATEV-Export Belegbilder mit Belegdaten“: `document.xml`, je Beleg eine XML-Datei (Buchungsdaten) und das PDF. Dazu kommen die Zahlungen aus dem „Betriebsprüferexport (GDPdU/IDEA)“ desselben Zeitraums (Buchungsjournal), ersatzweise aus den CSV-Listen mit „bezahlt am“.

Ziel (Philipp, 02.12.2026): Nach dem Umzug ergibt die EÜR **bis auf den Cent** dieselben Beträge wie in Lexware. Geprüft mit einem echten Jahresexport 2025: jede Zahlung mit gleichem Datum und Betrag, Summen gleich.

## Was übernommen wird

| Lexware | steuy |
|---|---|
| Ausgangsrechnung | Buchung „Einnahme“ mit dem PDF als Beleg (keine Rechnung mit Positionen) |
| Eingangsrechnung | Buchung „Ausgabe“ mit dem PDF als Beleg |
| Kunde / Lieferant (Name, Ort, USt-IdNr., Nummer) | Kontakt; vorhandene Kontakte werden über den Namen gefunden |

## Entscheidungen

- **Zahlungen stehen nicht im Belegarchiv.** Sie kommen aus dem Buchungsjournal (`Export_Journal.csv`, `app/domain/lexware_journal.py`): Eine Zahlung ist eine Buchung zwischen einem Finanzkonto und einem Debitor (Einnahme) oder Kreditor (Ausgabe), erkannt über die Kontengruppe im Kontenplan. Ihr Buchungsdatum ist das Zahlungsdatum, wie in der EÜR von Lexware.
  - Zuordnung über Art und Belegnummer (nur Buchstaben und Ziffern verglichen, Lexware schreibt „Seite 1“ und „Seite-1“), bei mehreren Belegen mit gleicher Nummer über Partner und offenen Betrag. Teilzahlungen werden einzeln erfasst.
  - Stornierte Zahlungen (gleiche Zahlung mit negativem Betrag) heben sich auf und werden nicht übernommen. Rückzahlungen an Kunden oder von Lieferanten meldet der Import zum Erfassen von Hand.
  - Zahlungen auf Rechnungen, die nicht im Belegarchiv stehen (Rechnung aus dem Vorjahr): Einnahme „Umsatzerlöse“ mit Nummer und Kunde aus dem Journal. Rechnungsdatum und PDF kommen aus dem Beleg-Export („Belege zum Archivieren“, Dateiname `JJJJ-MM-TT_Einnahme_<Nummer>_<Partner>.pdf`). Das Journal nennt bei einer Zahlung nur ihr eigenes Belegdatum; ohne Beleg-Export steht deshalb das Zahlungsdatum da, und der Import sagt das. Bei Ausgaben fehlt die Kategorie, sie werden gemeldet.
  - Schon erfasste Zahlungen (gleicher Tag und Betrag) werden übersprungen. Ist das Journal dabei, werden die CSV-Listen nicht verwendet.
- **Kategorie** nach Kontonummer (`KATEGORIE_NACH_KONTO` in `app/domain/datev_archiv.py`), so wie in Lexware gebucht. Ohne Zuordnung entsteht ein Entwurf unter „Zu prüfen“.
- **Stornos:** Lexware bucht einen Storno mit derselben Rechnungsnummer und negativem Betrag. Steuy übernimmt die Rechnung und storniert sie (Gegenbuchung). War die Rechnung nur ein Entwurf, werden beide übersprungen. Andere negative Beträge werden nicht übernommen und aufgelistet.
- **Offene Einnahmen** erscheinen unter „Zu prüfen“ und im Dashboard (offene Forderungen), damit die Zahlungen erfasst werden können.
- **Doppelte**: Derselbe Lexware-Beleg (gleiche Beleg-ID) in zwei Dateien wird einmal übernommen, so lassen sich Jahres- und Monatsexport kombinieren. Bei einem wiederholten Import zählt, wie viele Buchungen mit gleicher Art, Datum, Nummer, Betrag und Partner es schon gibt.
- **Zwei Lexware-Belege mit derselben PDF** (gleiche Nummer, auch verschiedene Lieferanten) werden beide übernommen, wie in Lexware. Ein Beleg trägt in steuy nur eine Buchung, die zweite kommt ohne PDF-Verknüpfung und als Hinweis „bitte prüfen, ob doppelt gebucht“.
- **Bewirtung** (Konten 6640 und 6644) ist in Lexware zweigeteilt. Geht der abzugsfähige Anteil ganzzahlig auf, wird der Beleg mit diesem betrieblichen Anteil unter „Sonstige Ausgaben“ festgeschrieben (eine eigene Zeile für Bewirtung fehlt noch), sonst Entwurf. Der Import zeigt einen Hinweis.
- **Werkzeuge und Kleingeräte** (6845) wie in Lexware als sofortige Ausgabe („Sonstige Ausgaben“). Liegt der Betrag über der GWG-Grenze, zeigt der Import einen Hinweis, dass eine Abschreibung nötig sein kann.
- **Dashboard „Nach Belegdatum“**: zum Vergleich mit der gleichnamigen Ansicht in Lexware. Volle Beträge nach Beleg- und Rechnungsdatum, egal ob bezahlt. Mit dem echten Jahresexport 2025 ergibt sie dieselben Einnahmen, Ausgaben und Differenz wie Lexware. Für die EÜR zählt weiter das Zahlungsdatum.
- **Betrieblicher Anteil bei Teilzahlungen**: gerundet wird auf die bis dahin gezahlte Summe, nicht je Zahlung. So ergibt die EÜR genau den Anteil am Gesamtbetrag (`anteile_je_zahlung` in `app/domain/buchung.py`).

## Offene Fachfragen (Steuerberatung)

- Passen die Kategorien je Konto? 6845 „Werkzeuge und Kleingeräte“ wird wie in Lexware übernommen (mit Hinweis über der GWG-Grenze). 135 „EDV-Software“ und 690 „Betriebsausstattung“ (GWG-Grenze, AfA) sowie 6430 „Sonstige Abgaben“ bleiben bewusst Entwürfe.
- Wie sollen Bewirtungskosten in der EÜR erscheinen (eigene Zeile, 70/30)?
- Gutschriften: Gegenbuchung zu welchem Beleg?
