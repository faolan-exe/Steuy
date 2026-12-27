# Häufige Fragen zu steuy

Antworten auf die Fragen, die Kleinunternehmer und Selbstständige am häufigsten stellen, bevor sie eine Buchhaltungssoftware zum Selbst-Hosten einsetzen. Keine Steuerberatung: Bei steuerlichen Fragen hilft deine Steuerberatung.

## Was ist steuy?

steuy ist eine kostenlose, selbst gehostete Buchhaltungssoftware für Kleinunternehmer und Kleingewerbe nach § 19 UStG. Du schreibst Angebote, Rechnungen und Lieferscheine, verwaltest Belege und Zahlungen, mahnst offene Rechnungen und bekommst am Jahresende die Werte für die Anlage EÜR. Die Software läuft auf deinem eigenen Rechner oder Server. Deine Daten bleiben dort, außer du schaltest selbst etwas ein, das sie verschickt, zum Beispiel den Mailversand oder die [KI](ki.md).

## Wer steckt hinter steuy?

Philipp (skyplayser, technischer Betriebswirt) und Tobi (faolan-exe, der gerade sein Gewerbe für IT-Dienstleistungen und Online-Shops eröffnet hat). Wir wollten nicht länger rund 350 Euro im Jahr für Buchhaltungssoftware zahlen und haben gebaut, was wir brauchen, ohne die Funktionen, die wir mitkaufen mussten und nie nutzten. steuy ist noch in der Alpha-Phase: Rückmeldungen als Issue auf GitHub helfen uns sehr.

## Für wen ist steuy gedacht?

Für Kleinunternehmer, Kleingewerbetreibende, Freiberufler und Selbstständige, die die **Kleinunternehmerregelung (§ 19 UStG)** nutzen und ihren Gewinn per **Einnahmen-Überschuss-Rechnung (EÜR)** ermitteln. Beispiele: Fotografen, Handwerker, Berater, Designer, Entwickler, kleine Online-Shops.

## Für wen ist steuy nicht geeignet?

Wer Umsatzsteuer ausweist (Regelbesteuerung), eine doppelte Buchführung oder Bilanz braucht oder Umsatzsteuer-Voranmeldungen direkt an das Finanzamt senden will. steuy rechnet **keine Umsatzsteuer** und hat **keine ELSTER-Schnittstelle**: Die Werte der Anlage EÜR trägst du selbst in ELSTER ein.

## Was kostet steuy?

Nichts. steuy ist kostenlos und ohne Abo. Du brauchst nur einen kleinen Rechner, auf dem es dauerhaft läuft, zum Beispiel einen gebrauchten Thin Client oder Mini-PC.

## Ist steuy Open Source?

steuy ist **quelloffen** (Source-available): Du kannst den gesamten Quellcode lesen, ändern und im eigenen Gewerbe nutzen. Die Lizenz ist die [PolyForm Shield License 1.0.0](../LICENSE). Sie verbietet nur, steuy oder eine Abwandlung als konkurrierendes Produkt oder Dienst anzubieten. Eine Open-Source-Lizenz im Sinne der OSI ist das deshalb nicht.

## Was heißt „selbst gehostet“?

steuy läuft auf einem Rechner, den du selbst betreibst, zum Beispiel zu Hause im Heimnetz. Es gibt keine Cloud, kein Kundenkonto bei uns und keine Weitergabe deiner Buchhaltungsdaten. Du bist selbst für Betrieb und Sicherung verantwortlich, dafür gehören die Daten dir.

## Brauche ich Linux-Kenntnisse?

Nein. Die [Anleitung für Einsteiger](thinclient.md) führt Schritt für Schritt vom leeren Thin Client oder Mini-PC bis zum laufenden steuy. Wer schon einen Proxmox- oder Docker-Server hat, installiert mit einem Befehl ([Proxmox-Container](lxc.md), [Docker](betrieb.md)).

## Welche Hardware brauche ich?

Ein 64-Bit-Rechner (x86_64) mit 1 GB RAM und 10 GB Speicher reicht, empfohlen sind 2 GB RAM und eine SSD. Ein gebrauchter Dell Wyse 5070 ist ideal. Details stehen unter [Mindestanforderungen](../README.md#mindestanforderungen). Auf ARM-Geräten (z. B. Raspberry Pi) ist steuy nicht getestet.

## Kann ich steuy vor der Installation ausprobieren?

Ja, in der [Live-Demo](https://steuy.philsit.de). Sie läuft ohne Anmeldung mit einer erfundenen Musterfirma, ein Rundgang erklärt alle Bereiche. Alle Änderungen werden alle 15 Minuten zurückgesetzt.

## Welche Funktionen hat steuy?

- Angebote, Rechnungen, Lieferscheine und Rechnungskorrekturen mit PDF/A und E-Mail-Versand, auf Wunsch mit QR-Code für die Überweisung
- Eigenes Drucklayout mit Logo, Farben und sechs Vorlagen
- Zahlungseingänge, Teilzahlungen, Skonto, Mahnwesen mit Erinnerung und Mahnstufen
- Rechnungen und Angebote kopieren, eigene Kategorien für Einnahmen und Ausgaben
- Belege hochladen oder per Scanner einlesen, mit Texterkennung und Vorschlägen, auf Wunsch mit KI vollständig ausgefüllt
- Belege und Rechnungen nach Name, Nummer oder Betrag suchen und sortieren
- EÜR-Auswertung nach Zuflussprinzip, Dashboard mit Jahresziel
- Anlagegüter mit Abschreibung
- Umzug von Lexware, Import von WooCommerce-Bestellungen
- Kundenportal: Rechnungen online abrufen, per QR-Code bezahlen, Angebote annehmen
- E-Rechnung (ZUGFeRD, XRechnung), vor dem Festschreiben amtlich geprüft
- Rollen und Rechte, Zwei-Faktor-Anmeldung, Updates per Klick, heller und dunkler Modus

Die vollständige Liste steht in der [README](../README.md#funktionen).

## Kann ich eine Rechnung ohne Namen und Adresse des Kunden schreiben?

Ja, bis 250,00 € brutto. Das ist eine Kleinbetragsrechnung (§ 33 UStDV), etwa für Verkäufe vor Ort oder an Privatkunden. Unter *Rechnungen* gibt es dafür den Knopf **Ausgangsbeleg**: Der Kundenteil ist eingeklappt, beim Finalisieren ist „gleich als bezahlt erfassen“ schon angehakt (Zahlungsart wählbar, Standard bar). In einer normalen Rechnung darf der Kunde bis zu diesem Betrag ebenfalls leer bleiben. Über 250,00 € verlangt steuy Name und Anschrift. Eine E-Rechnung entsteht ohne Empfänger nicht, Kleinbetragsrechnungen sind davon ausgenommen.

## Kann ich mit einem Scanner direkt Belege erfassen?

Ja. Der **Scan-Eingang** nimmt Scans von deinem Scanner (z. B. Brother ADS-1800W) über eine eingebaute Netzwerkfreigabe entgegen und legt sie als Belege an, mit Texterkennung. Einschalten geht in den Einstellungen mit einem Haken, siehe [Scanner anbinden](scanner.md).

## Kann steuy Belege mit KI ausfüllen?

Ja, freiwillig und mit deinem eigenen API-Schlüssel von Anthropic. Neue Belege werden dann automatisch gelesen und ausgefüllt, du prüfst und schreibst fest. Dazu gibt es eine Chat-Hilfe für Fragen zu steuy und zu Steuern. Ohne Schlüssel verlässt nichts deinen Server: [KI](ki.md).

## Kann ich von Lexware zu steuy umziehen?

Ja. steuy importiert das DATEV-Archiv und die CSV-Zahlungslisten aus Lexware, prüft die Daten und legt sie als Entwürfe an. Ablauf und Grenzen: [Umzug von Lexware](lexware-import.md).

## Werden E-Rechnungen unterstützt (ZUGFeRD, XRechnung)?

Ja, in beide Richtungen. Eingehende E-Rechnungen (XRechnung, ZUGFeRD) liest steuy ein und bewahrt sie im Originalformat auf. Eigene Rechnungen kann steuy als **ZUGFeRD-PDF** (EN 16931) festschreiben, bei Kunden mit Leitweg-ID als XRechnung. Vor dem Festschreiben prüft steuy jede E-Rechnung gegen dieselben amtlichen Regeln (EN 16931, XRechnung 3.0.2) wie das KoSIT-Prüftool. Mehr dazu unter [E-Rechnung erzeugen](e-rechnung.md).

## Können meine Kunden Rechnungen online abrufen und Angebote annehmen?

Ja, über das **Kundenportal**. Jede Mail zu Rechnung, Angebot, Lieferschein oder Mahnung enthält einen persönlichen Link. Dort sieht dein Kunde den Stand, lädt PDF und E-Rechnung herunter, bezahlt per QR-Code und nimmt Angebote verbindlich an. Dafür braucht steuy eine öffentliche https-Adresse, nach außen freigeben musst du nur das Portal: [Kundenportal](kundenportal.md).

## Gibt es einen dunklen Modus?

Ja. steuy folgt automatisch der Einstellung deines Systems. Die Sonne bzw. der Mond oben rechts schaltet um, unter *Einstellungen → Darstellung* stellst du hell, dunkel oder automatisch fest ein. Rechnungen, PDFs und das Kundenportal bleiben immer hell.

## Ist steuy GoBD-konform?

steuy setzt die technischen Anforderungen um, die die GoBD an Unveränderbarkeit und Nachvollziehbarkeit stellen: Festgeschriebene Buchungen und Rechnungen lassen sich nicht mehr ändern oder löschen (Korrektur nur per Storno), Belege werden mit Prüfsumme unveränderlich abgelegt, jede Änderung steht im Protokoll. Eine Zertifizierung gibt es nicht, und die Verantwortung für die ordnungsgemäße Buchführung bleibt bei dir. Details: [GoBD im Code](domain/gobd.md).

## Wie sichere ich meine Daten?

Ein Skript sichert Datenbank und Belege, auf Wunsch jede Nacht automatisch. Die Sicherung gehört zusätzlich auf ein zweites Gerät. Anleitung: [Betrieb und Sicherung](betrieb.md).

## Wie komme ich zu Updates?

Unter *Einstellungen → Update* in steuy. Die App zeigt, was neu ist, sichert vorher und aktualisiert auf Knopfdruck.

## Wie kann ich mithelfen oder einen Fehler melden?

Als Issue auf GitHub. Sicherheitslücken bitte vertraulich melden, siehe [SECURITY.md](../SECURITY.md). Regeln für Beiträge stehen in [CONTRIBUTING.md](../CONTRIBUTING.md).
