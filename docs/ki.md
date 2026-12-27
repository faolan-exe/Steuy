# KI: Belege automatisch ausfüllen und Chat-Hilfe

steuy kann neue Belege von **Claude**, der KI von Anthropic, auslesen lassen und Fragen im Chat beantworten. Beides ist freiwillig: Ohne eigenen API-Schlüssel ist die KI aus, und nichts verlässt deinen Server. Die eingebaute Texterkennung arbeitet weiter ohne KI.

## Einrichten

1. Auf [platform.claude.com](https://platform.claude.com) ein Konto anlegen und Guthaben aufladen. Ein Abo bei claude.ai ist etwas anderes.
2. Dort unter „API Keys“ einen Schlüssel erzeugen. Am besten gleich ein Ausgabenlimit setzen.
3. In steuy unter *Einstellungen → KI* einfügen und speichern. steuy prüft die Verbindung sofort, das kostet nichts.

Den Schlüssel speichert steuy verschlüsselt und zeigt ihn nie wieder an. Eintragen und ändern kann ihn nur, wer die Einstellungen bearbeiten darf.

**Modelle:** Claude Opus 5.6 liest am genauesten und ist voreingestellt, Sonnet 5.6 kostet die Hälfte, Haiku 5.5 einen Bruchteil. Die Preise stehen bei der Auswahl. Abgerechnet wird direkt zwischen dir und Anthropic.

## Belege automatisch ausfüllen

Jeder neue Beleg aus Upload oder Scanner wird im Hintergrund gelesen. Nach einigen Sekunden sind ausgefüllt: Einnahme oder Ausgabe, Lieferant oder Kunde (mit dem passenden Kontakt), Belegnummer, Datum, Betrag, Kategorie, Beschreibung und Zahlung.

- **Du buchst, nicht die KI.** Alles ist ein Vorschlag, bis du prüfst und festschreibst.
- Bist du schon am Tippen, überschreibt steuy nichts, sondern bietet das Übernehmen an.
- Bei E-Rechnungen gelten die Werte aus der Datei. Die KI ergänzt nur Kategorie, Beschreibung und was fehlt.
- Sind sich KI und Texterkennung beim Betrag nicht einig, steht ein Hinweis am Beleg.
- Fremde Währungen trägt steuy nicht als Euro ein. Der Euro-Betrag kommt vom Kontoauszug.
- Sieht etwas nach einer Anschaffung über mehrere Jahre aus, weist steuy auf die Abschreibung hin. Entscheiden musst du.
- Ältere Belege liest du mit **Mit KI ausfüllen** auf der Belegseite nach. Importierte Archive schickt steuy nie von selbst an die KI.

PDFs dürfen höchstens 20 Seiten haben und keinen Passwortschutz.

## Chat-Hilfe

Das Symbol unten rechts ist auf jeder Seite da. Die Chat-Hilfe erklärt, wie etwas in steuy geht, und beantwortet allgemeine Steuerfragen für Kleinunternehmer. Bei Beträgen und Fristen kann sie auf amtlichen Seiten nachsehen, zum Beispiel gesetze-im-internet.de, und nennt die Quellen. Diese Suche rechnet Anthropic zusätzlich ab.

Sie sieht **keine** Zahlen, Belege oder Kontakte und kann in steuy nichts ändern. Der Verlauf bleibt nur im geöffneten Browser-Tab. Antworten können falsch sein und ersetzen keine Steuerberatung.

Fragen stellen kann jeder angemeldete Nutzer, auf Kosten des hinterlegten Schlüssels.

## Datenschutz

| Was | Geht an Anthropic |
|---|---|
| Neue Belege (Upload, Scanner) | ja, die ganze Datei, wenn „Belege automatisch ausfüllen“ an ist |
| Name des Betriebs, Namen der Kategorien | ja, zusammen mit dem Beleg |
| Fragen im Chat und die geöffnete Seite (nur der Pfad) | ja, wenn die Chat-Hilfe an ist |
| Eigene Rechnungen, Kontakte, Auswertungen, Zahlungen | nein |

Anthropic sitzt in den USA und speichert Anfragen zeitweise, bei den großen Modellen in der Regel bis zu 30 Tage. Stehen Daten deiner Kunden auf Belegen, ist Anthropic Auftragsverarbeiter: Nimm es in dein Verzeichnis der Verarbeitungstätigkeiten und in deine Datenschutzerklärung auf. Maßgeblich sind die Bedingungen von Anthropic.

Löschst du den Schlüssel in den Einstellungen, ist die KI sofort ganz aus.

## steuy mit einem Browser-Assistenten bedienen

Assistenten wie Claude im Browser finden sich in steuy über die Beschriftungen zurecht: Alle Felder haben Namen, Auswahlfelder nehmen den genauen Text eines Eintrags an, und „Zum Inhalt springen“ überspringt das Menü. Lass Festschreiben und Senden immer selbst bestätigen: Festgeschriebenes lässt sich nicht mehr ändern.
