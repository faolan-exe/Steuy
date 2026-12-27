# Roadmap: was steuy kann und was als Nächstes kommt

steuy ist in der **Alpha-Phase**. Es kann noch Fehler geben und wird aktiv weiterentwickelt, Datenmodell und Abläufe können sich ändern. Beim Update per Klick macht steuy vorher eine Sicherung. Trotzdem gilt: Lege Sicherungen auf ein zweites Gerät und prüfe die Werte der Anlage EÜR vor der Abgabe selbst oder mit deiner Steuerberatung. Die Reihenfolge unten ist ein Plan, keine Zusage.

## Schon da

- Angebote, Rechnungen, Lieferscheine, Rechnungskorrekturen und Storno, PDF/A, E-Mail-Versand, QR-Code für die Überweisung, eigenes Drucklayout
- E-Rechnung erzeugen (ZUGFeRD-PDF und XRechnung-XML), vor dem Festschreiben gegen die amtlichen Regeln geprüft
- Kundenportal: persönlicher Link in jeder Mail, PDF und E-Rechnung herunterladen, per QR-Code bezahlen, Angebote online annehmen
- Anmeldung per Passkey (WebAuthn), auch ohne Passwort und Code
- Wiederkehrende Rechnungen für Abos und Dauerkunden (monatlich bis jährlich, mit Platzhaltern, auf Wunsch automatisch festgeschrieben und verschickt)
- Zahlungen und Teilzahlungen, Mahnwesen von Hand oder automatisch
- Belege mit Texterkennung, Scan-Eingang vom Scanner mit eingebauter Netzwerkfreigabe
- KI mit eigenem API-Schlüssel: Belege automatisch ausfüllen, Chat-Hilfe
- Ort zur Postleitzahl, Suche und Sortierung in Belegen und Rechnungen
- EÜR nach Zuflussprinzip, Dashboard, Anlagegüter mit Abschreibung
- Umzug von Lexware (DATEV-Archiv und Zahlungslisten), WooCommerce-Import
- Rollen und Rechte, Zwei-Faktor-Anmeldung, unveränderliche Buchungen (GoBD)
- Update-Suche (abschaltbar) und Updates per Klick, Sicherungsskript, Exporte (Jahresexport mit Prüfsummen, Wechsel-Export, Gesamtexport)
- Heller und dunkler Modus, automatisch nach Systemeinstellung
- Installation auf Proxmox mit einem Befehl
- Dokumentations-Website mit Suche

## Als Nächstes (in dieser Reihenfolge)

1. **Fertiges Docker-Image** (amd64 und arm64), damit die Installation nicht mehr 30 Minuten baut
2. **Bankabgleich:** Kontoumsätze importieren (CAMT.053, CSV) und Zahlungen automatisch zuordnen

## Danach (Ideen, noch nicht geplant)

- Pauschalen wie Homeoffice, Fahrten mit dem Privat-Pkw und Verpflegungsmehraufwand (die fachlichen Regeln zuerst mit der Steuerberatung klären)
- Kassenbuch für Barzahlungen
- Belege per E-Mail einliefern, Teilen vom Handy, installierbare Web-App (PWA)
- Automatisches HTTPS und tägliche Sicherung als eigener Container
- Fristen-Übersicht mit Kalender-Feed
- Live-Vorschau der Rechnung neben dem Editor
- Teilmengen beim Lieferschein, Teilrechnung und Teilstorno

## Nicht geplant

steuy bleibt eine Buchhaltung für **Kleinunternehmer nach § 19 UStG mit EÜR**. Deshalb gibt es keine Umsatzsteuer-Voranmeldung, keine ELSTER-Übermittlung, keine doppelte Buchführung mit Kontenrahmen (SKR03/SKR04) und kein Reverse Charge. Wer das braucht, ist mit anderer Software besser bedient.

## Wünsche und Fehler

Wünsche und Fehler bitte als [Issue auf GitHub](https://github.com/faolan-exe/Steuy/issues) melden. Sicherheitslücken bitte vertraulich, siehe [SECURITY.md](../SECURITY.md).
