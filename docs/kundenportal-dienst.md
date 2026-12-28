# Kundenportal als eigener Dienst

Das Kundenportal ist ein eigener kleiner Dienst für deine Kunden. Es steht getrennt von steuy im Internet. steuy selbst bleibt im eigenen Netz.

Deine Kunden können dort:

- Belege über den Link aus deiner E-Mail ansehen, nach Eingabe ihrer Postleitzahl,
- PDF und E-Rechnung herunterladen und per QR-Code bezahlen,
- Angebote annehmen oder ablehnen, auf Wunsch mit Unterschrift,
- melden, dass sie eine Rechnung bezahlt haben,
- ein Kundenkonto anlegen und darin alle ihre Rechnungen, Angebote und Zahlungen sehen,
- aus dem Kundenkonto ein Angebot anfragen.

Ohne verbundenes Kundenportal bleibt alles wie bisher: Kundenlinks öffnen die [in steuy eingebauten Seiten](kundenportal.md).

## Warum getrennt?

Was offen im Internet steht, wird angegriffen. Deshalb steht dort nur das Portal, nicht die Buchhaltung.

```
Kunde ──https──▶ Kundenportal ◀──https── steuy (im eigenen Netz)
                 (öffentlich)            baut jede Verbindung selbst auf
```

- **Nur steuy baut Verbindungen auf.** Es schiebt freigegebene Belege ins Portal und holt ab, was Kunden dort getan haben. Das Portal kann steuy nicht erreichen und hat keine Zugangsdaten dafür.
- **Im Portal liegt nur eine Kopie** dessen, was Kunden sehen dürfen: Belege, die du verschickt hast, und für Kunden mit Konto ihre eigenen Belege. Entwürfe, Ausgaben und Auswertungen sind dort nie.
- **steuy traut dem Portal nicht.** Alles, was von dort kommt, wird geprüft wie die Eingabe eines Fremden. Wer das Portal übernimmt, sieht, was dort liegt, und kann Kundenaktionen vortäuschen, mehr nicht: Er kann nichts buchen, nichts löschen, keine Mails mit eigenem Text verschicken und kein Kundenkonto vortäuschen, um an weitere Belege zu kommen.
- **Alles hat Obergrenzen.** Für jede Art von Meldung aus dem Portal gilt in steuy eine Grenze je Kunde, je Beleg und insgesamt, auch für die Mails an dich. Kommen sehr viele ungültige Meldungen, hält steuy die Verbindung an und schreibt dir. Antwortet das Portal nicht oder nur schleppend, hält das in steuy nichts auf: Rechnungen gehen trotzdem raus, der Abgleich holt später nach.

## Einrichten

1. Das Kundenportal auf einem eigenen kleinen Server oder Container installieren, **nicht** auf demselben Rechner wie steuy. Die Anleitung steht im Repository [steuy-Kundenportal](https://github.com/skyplayser/Steuy-Kundenportal) unter [docs/installation.md](https://github.com/skyplayser/Steuy-Kundenportal/blob/main/docs/installation.md).
2. Dort eine Adresse mit https einrichten, zum Beispiel `portal.meinefirma.de`.
3. In steuy unter **Einstellungen → Kundenportal** die Adresse und den Kopplungsschlüssel eintragen und speichern. steuy fragt dafür noch einmal nach deinem Passwort.
4. **Verbindung prüfen**, dann **einschalten**.

Ab dann zeigen die Links in deinen E-Mails auf das Portal. Die in steuy eingebauten Kundenseiten sind abgeschaltet, steuy braucht keine öffentliche Adresse mehr.

Den Abgleich macht steuy im Hintergrund von selbst: Geänderte Belege gehen innerhalb von Sekunden ins Portal, Kundenaktionen kommen innerhalb von Sekunden an. Vor dem Versand einer E-Mail schiebt steuy den Beleg sofort hinüber, damit der Link beim Ankommen der Mail schon funktioniert.

!!! note "Wer nicht mit Docker arbeitet"
    Der Abgleich läuft im Zeitplan-Container. Ohne ihn startest du den Dauerlauf selbst mit `flask portal-dienst`, oder einen einzelnen Abgleich mit `flask portal-abgleich`.

## Was ins Portal geht

| Was | Wann |
|---|---|
| Name, Anschrift, Kontakt, USt-IdNr., Bankverbindung, Logo und Datenschutzhinweis deiner Firma | immer |
| Rechnung, Angebot, Rechnungskorrektur, Lieferschein mit PDF, E-Rechnung und Mahnungen | sobald es einen Kundenlink gibt. Er entsteht, wenn du den Dialog „Per E-Mail senden“ öffnest (auch wenn du dann nicht sendest) oder den Link von Hand erzeugst |
| Alle festgeschriebenen Belege eines Kunden | sobald der Kunde ein Kundenkonto hat |
| Name, E-Mail-Adresse und Postleitzahl des Kunden | für Kunden, von denen ein Beleg im Portal liegt |

Sperrst du einen Kundenlink, zieht steuy ihn sofort aus dem Portal zurück. Ist das Portal in dem Moment nicht erreichbar, sagt steuy das und holt es nach, sobald es wieder da ist. Entwürfe gehen nie hinüber. Deine Steuernummer auch nicht: Sie steht auf den Belegen, aber nicht im Impressum des Portals.

Fragt das Portal nach der Postleitzahl (Einstellungen → Rechnungen), ist es die der Rechnungsanschrift, sonst die des Kunden. Fehlt beides, gibt es keine Abfrage: Dann schützt allein der Link.

## Unterschrift anfordern

Bei neuen Angeboten ist **Unterschrift anfordern** eingeschaltet. Brauchst du keine, schaltest du es im Angebot vor dem Festschreiben aus. Sonst unterschreibt der Kunde beim Annehmen im Portal mit Finger, Stift oder Maus. Am Angebot siehst du danach die Unterschrift, den Namen, den Zeitpunkt und von welcher Adresse sie kam. Im Protokoll steht dazu die Prüfsumme des PDFs, das der Kunde vor sich hatte.

Die Annahme gilt nur für genau dieses Angebot. Meldet das Portal eine Annahme zu einem anderen Stand, übernimmt steuy sie nicht.

!!! warning "Keine qualifizierte Signatur"
    Die Unterschrift ist ein gezeichnetes Bild mit Zeitpunkt und Adresse. Das ist ein Beleg dafür, dass dein Kunde angenommen hat, aber keine qualifizierte elektronische Signatur. Wo ein Gesetz die Schriftform verlangt, reicht das nicht. Im Zweifel: Rechtsberatung fragen.

## „Ich habe bezahlt“

Meldet ein Kunde im Portal eine Zahlung, erscheint sie in steuy unter **Zu prüfen** und an der Rechnung. Du bekommst eine E-Mail.

Das ist nur ein Hinweis, gebucht wird dadurch nichts:

- Ist das Geld auf dem Konto, erfasst du die Zahlung wie immer. Damit ist die Meldung bestätigt, und der Kunde sieht die Rechnung als bezahlt.
- Ist es nicht angekommen, verwirfst du die Meldung an der Rechnung. Der Kunde sieht im Portal, dass die Zahlung nicht gefunden wurde, und kann sie erneut melden.

## Kundenkonten

Schaltest du unter *Einstellungen → Kundenportal* Kundenkonten ein, fragt das Portal einen Kunden nach dem Öffnen eines Links: Konto anlegen oder als Gast weiter.

- Je Kundennummer gibt es ein Konto.
- Angemeldet wird ohne Passwort: Der Kunde bekommt einen Code per E-Mail. Die Mail verschickt steuy, mit festem Text, und nur an die Adresse, die beim Kunden hinterlegt ist. Dafür muss der [E-Mail-Versand](email.md) eingerichtet sein.
- Den Code für ein **neues** Konto erzeugt und prüft steuy selbst, das Portal reicht nur weiter, was der Kunde eintippt. Ein Konto öffnet alle festgeschriebenen Belege dieses Kunden, auch die nie verschickten. Deshalb entsteht es nur, wenn jemand den Code aus dem Postfach des Kunden eingibt. Du bekommst zu jedem neuen Konto eine E-Mail.
- Ob ein Kunde ein Konto hat, steht in steuy. Setzt du das Portal neu auf, sind die Konten nach dem nächsten Abgleich wieder da.
- Ein Konto ist nur möglich, wenn beim Kunden eine E-Mail-Adresse steht und dieselbe Adresse bei keinem zweiten Kunden.
- Am Kontakt siehst du, ob ein Konto besteht, und kannst es sperren. Schaltest du Kundenkonten ganz ab oder archivierst den Kunden, verschwinden seine nicht verschickten Belege von selbst aus dem Portal.
- Einen Beleg, bei dem du den Kunden eingetippt statt ausgewählt hast, verbindet steuy nur dann mit dem vorhandenen Kunden, wenn auch die Postleitzahl dieselbe ist. So landet der Beleg eines Namensvetters nicht im falschen Kundenkonto.
- Der Kunde kann sein Konto jederzeit selbst löschen. Seine Belege erreicht er weiter über die Links in deinen E-Mails.

Mit **Kunden mit Konto dürfen Angebote anfragen** bekommt das Konto ein Formular dafür. Anfragen findest du unter *Angebote → Anfragen von Kunden* und unter *Zu prüfen*.

## Datenschutzhinweis

Das Portal zeigt unten „Impressum“ und „Datenschutz“. Das Impressum entsteht aus deinen Firmendaten. Den Datenschutzhinweis trägst du unter *Einstellungen → Kundenportal* ein. Ohne eigenen Text zeigt das Portal einen kurzen Standardtext, der beschreibt, was es technisch tut: welche Daten es verarbeitet und dass es nur Cookies setzt, die es für Anmeldung und Formulare braucht. Ob das für dich reicht, kann steuy nicht beurteilen. Im Zweifel: Rechtsberatung fragen.

## Wenn etwas nicht klappt

| Was du siehst | Was hilft |
|---|---|
| „Das Kundenportal ist nicht erreichbar“ | Adresse prüfen. steuy muss das Portal über https erreichen können. |
| „lehnt die Signatur ab“ | Kopplungsschlüssel prüfen. Die Uhren beider Rechner dürfen höchstens fünf Minuten auseinander liegen. |
| „lässt diese Adresse nicht zu“ | Auf dem Portal ist eingestellt, von welcher Adresse steuy kommen darf, und sie stimmt nicht. |
| „leitet auf eine andere Adresse weiter“ | Die endgültige Adresse eintragen, mit `https://`. steuy folgt keinen Weiterleitungen. |
| Hinweis auf einen nicht eingetragenen Reverse Proxy | Auf dem Rechner des Portals dessen Adresse eintragen, siehe Anleitung des Portals. |
| Im Portal fehlt ein Beleg | Unter *Einstellungen → Kundenportal* steht, wenn das Portal einen Beleg nicht annimmt (z. B. PDF über 25 MB). Sonst: *Alles neu übertragen*. |
| „meldet schon wieder eine neue Installation“ | Das Portal wurde innerhalb weniger Stunden mehrfach neu aufgesetzt, oder dort stimmt etwas nicht. Prüfen, dann *Alles neu übertragen*. |
| „Angehalten: … ungewöhnlich viele ungültige Meldungen“ | steuy hat die Verbindung selbst getrennt. Das Portal prüfen oder neu aufsetzen, danach wieder einschalten. In der Buchhaltung ist nichts verändert. |
| Kunde bekommt keinen Code | E-Mail-Versand in steuy prüfen, und ob beim Kunden die richtige Adresse steht. |

Wurde das Portal neu aufgesetzt, bemerkt steuy das und überträgt von selbst alles noch einmal, auch welche Kunden ein Konto haben. Kunden müssen sich danach nur neu anmelden.

Nimmt das Portal einen einzelnen Beleg nicht an, versucht steuy es stündlich wieder und überträgt alles andere trotzdem.

## Trennen

*Einstellungen → Kundenportal*: Haken bei „einschalten“ entfernen. steuy löscht dabei im Portal alles, was es dorthin gelegt hat, und alle Kundenkonten (welche Kunden ein Konto hatten, merkt sich steuy). Das gilt auch, wenn steuy die Verbindung vorher selbst angehalten hatte. Schon verschickte Links ins Portal funktionieren danach nicht mehr. Neue Links zeigen wieder auf die in steuy eingebauten Seiten (falls dafür eine öffentliche Adresse eingetragen ist).

Ist das Portal in dem Moment nicht erreichbar, sagt steuy das: Dann liegen die Kopien dort noch, und du schaltest das Portal selbst ab oder setzt es neu auf. Dasselbe gilt, wenn du eine andere Adresse oder einen anderen Schlüssel einträgst.

Schaltest du wieder ein, leert steuy das Portal zuerst und füllt es dann neu. So liegt dort nie etwas, das steuy nicht selbst hingelegt hat.
