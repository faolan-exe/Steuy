# steuy sicher im Internet betreiben

steuy ist für das eigene Netz gebaut, lässt sich aber so betreiben, dass es aus dem Internet erreichbar ist. Diese Seite sagt, was steuy selbst absichert, was du einstellen musst und woran du erkennst, dass etwas nicht stimmt.

## In Kürze

1. Nach außen **nur über HTTPS mit einem Domainnamen**, nie Port 80 oder 8000 weiterleiten.
2. Die erste Einrichtung **im eigenen Netz** machen, bevor steuy von außen erreichbar ist.
3. Für alle Konten **Zwei-Faktor-Anmeldung oder Passkey** vorschreiben (*Einstellungen → Nutzer*).
4. Nach jedem Update auf *Einstellungen → Update* sehen: Steht dort „Sicherheit: bitte prüfen“, tun, was da steht.
5. Sicherungen an einen zweiten Ort kopieren (siehe [Betrieb](betrieb.md)).

## Muss steuy überhaupt ins Internet?

Oft nicht. Zwei Gründe gibt es dafür, und für beide gibt es einen Weg, bei dem die Buchhaltung zu Hause bleibt:

| Du willst | Besserer Weg |
|---|---|
| unterwegs selbst auf steuy zugreifen | ein VPN ins eigene Netz (z. B. WireGuard, oft im Router eingebaut) |
| dass Kunden Belege online sehen, Angebote annehmen, Zahlungen melden | das [Kundenportal als eigener Dienst](kundenportal-dienst.md): Nur das Portal steht im Internet, steuy ruft es von innen an |

Steht steuy trotzdem im Internet, gilt der Rest dieser Seite.

## Was steuy absichert

**Anmeldung**

- Nach fünf falschen Passwörtern von einer Adresse ist diese für 15 Minuten gesperrt, ebenso der zweite Faktor. Bei IPv6 zählt das ganze Netz eines Anschlusses.
- Fremde können dich nicht aussperren: Ein Gerät, von dem du dich schon einmal angemeldet hast, hat seinen eigenen Zähler und kommt weiter hinein.
- **Abmelden gilt überall.** Auch ein Passwortwechsel und das Zurücksetzen durch einen Admin beenden alle laufenden Anmeldungen des Kontos, auf jedem Gerät.
- Spätestens nach sieben Tagen ist eine neue Anmeldung nötig (`SITZUNG_MAX_TAGE`), nach acht Stunden ohne Aktivität ohnehin (`LEERLAUF_STUNDEN`).
- Einen Passkey oder die Zwei-Faktor-Anmeldung einzurichten verlangt das Passwort noch einmal, ebenso jede Änderung an Nutzern und Rechten. Wer nur an einen offenen Rechner kommt, kann sich so keinen eigenen Zugang anlegen.
- Wird beim zweiten Schritt mehrfach ein falscher Code eingegeben, bekommst du eine Mail: Dann kennt jemand dein Passwort.
- Admins sehen unter *Einstellungen → Nutzer* die Passkeys jedes Kontos und können sie entfernen.

**Einrichtung**

Solange steuy nicht eingerichtet ist, wird Admin, wer den Assistenten zuerst abschickt. Deshalb geht die Einrichtung nur aus dem eigenen Netz. Steht der Server nur im Internet, trägst du in der `.env` einen selbst gewählten `EINRICHTUNGS_CODE=…` ein (mindestens 16 Zeichen), startest neu und gibst ihn auf der Seite ein. Danach kannst du die Zeile wieder löschen. Ist ein Code gesetzt oder in `BASIS_URL` schon eine https-Adresse eingetragen, verlangt steuy den Code immer, auch aus dem eigenen Netz.

**Anfragen und Dateien**

- Ohne Anmeldung nimmt steuy nur kleine Anfragen an (1 MB). Große Uploads gehen nur angemeldet und nur auf den Seiten für Belege, Import und Logo.
- Belege, Scans und importierte Archive sind fremde Dateien. Texterkennung und Auslesen begrenzen Größe und Laufzeit. Eine kaputte oder präparierte Datei bricht weder den Upload noch den Scan-Eingang ab.

**KI (nur mit eigenem API-Schlüssel)**

- Ohne Schlüssel geht nichts an Anthropic. Der Schlüssel liegt verschlüsselt in der Datenbank und erscheint weder auf Seiten noch in Protokollen.
- Antworten der KI sind nur Vorschläge: steuy prüft jeden Wert und bucht nie von selbst. Text auf einem präparierten Beleg kann höchstens falsche Vorschläge auslösen.
- Die Chat-Hilfe hat keinen Zugriff auf deine Daten. Was genau hinausgeht, steht unter [KI](ki.md#datenschutz).

**Server (Installation mit Docker)**

- Die App läuft ohne Sonderrechte, ihr Programmordner ist nur lesbar.
- Sie meldet sich an der Datenbank mit einer eingeschränkten Rolle an, die nur Zeilen lesen und schreiben darf. Das Passwort der Hauptrolle kennt nur der Dienst `vorbereitung`, der bei jedem Start kurz läuft, die Tabellen auf den neuesten Stand bringt und dann endet. Die Unveränderbarkeit der festgeschriebenen Buchungen und das Änderungsprotokoll lassen sich so auch nach einem Einbruch in die App nicht abschalten.
- Die Scanner-Freigabe hat ein eigenes Netz und erreicht die Datenbank nicht.
- Das Update per Knopfdruck prüft die Anfrage streng, spielt nur neuere Versionen ein und sichert vorher.

## Webserver

Bei der Installation im LXC-Container steht nginx vor steuy. Das Skript `scripts/webserver-einrichten.sh` richtet ihn ein, und jedes Update bringt ihn auf den aktuellen Stand:

- **Echte Adresse der Besucher.** Steht noch ein Reverse Proxy mit dem Zertifikat davor (Nginx Proxy Manager, Caddy, Traefik), gilt die Adresse, die er meldet. Der Proxy muss dazu `X-Forwarded-For` und `X-Forwarded-Proto` weitergeben, das ist bei allen dreien die Voreinstellung. Angaben von außerhalb des eigenen Netzes zählen nicht.
- **Bremse für Anmeldeversuche.** Abgeschickte Anmeldungen und Eingaben auf Kundenlinks sind je Adresse auf wenige pro Minute begrenzt.
- **Kleine Anfragen als Standard** (2 MB), große nur auf den Upload-Seiten.
- Der Schlüssel eines Kundenlinks steht nicht im Zugriffsprotokoll.

Deine eigene Seite `/etc/nginx/sites-available/steuy` mit `server_name` und Zertifikat bleibt erhalten. Das Skript ersetzt nur den Teil, der an steuy weiterleitet, durch die Zeile `include snippets/steuy-app.conf;`.

**Bestehende Installation:** Nach dem Update auf diese Version einmalig als root im Ordner von steuy ausführen:

```sh
sh scripts/webserver-einrichten.sh
```

**Vorher prüfen:** Steht noch ein Reverse Proxy davor, muss er `X-Forwarded-For` und `X-Forwarded-Proto` weitergeben (Nginx Proxy Manager, Caddy und Traefik tun das von sich aus, Apache und HAProxy nur mit eigener Einstellung). Fehlt `X-Forwarded-Proto`, hält steuy die Verbindung nach der Umstellung für unverschlüsselt und lässt von außen niemanden mehr durch.

Solange der Lauf fehlt, erinnert *Einstellungen → Update* daran. Künftige Updates erledigen es selbst. Hast du die nginx-Seite stark umgebaut, lässt das Skript sie unverändert und sagt das. Dann die Datei umbenennen, das Skript noch einmal starten und `server_name` und Zertifikat in die neue Seite übernehmen.

`PROXY_ANZAHL` bleibt bei dieser Installation **1**, auch mit einem zweiten Proxy davor: nginx reicht steuy nur noch die geprüfte Adresse weiter.

### Ohne den mitgelieferten nginx

Bei einer reinen Docker-Installation hinter einem eigenen Reverse Proxy:

- `PROXY_ANZAHL=1` in die `.env`. Mit 0 hält steuy alle Besucher für den Proxy.
- Der Proxy muss `X-Forwarded-For` **überschreiben** (nicht anhängen) und `X-Forwarded-Proto` setzen.
- Hängt der Proxy als Docker-Container im Netz von steuy (`steuy_default`), bleibt das so: App und Datenbank sind weiter in diesem Netz.
- Empfohlen: im Proxy die Anfragegröße begrenzen und Anmeldeversuche bremsen, so wie es `scripts/webserver-einrichten.sh` für nginx tut.

Ob der Aufbau stimmt, zeigt *Einstellungen → Update* ganz unten unter **„So sieht steuy dich gerade“**: Von unterwegs muss dort deine eigene Adresse stehen und „https“, nicht die Adresse des Proxys.

## Einstellungen in der `.env`

| Einstellung | Wirkung |
|---|---|
| `PROXY_ANZAHL` | Anzahl der Reverse Proxys direkt vor steuy, siehe oben |
| `BASIS_URL` | öffentliche Adresse mit `https://`, für Links in E-Mails |
| `SESSION_COOKIE_SECURE` | leer lassen: Über https geht das Cookie automatisch nur verschlüsselt |
| `SITZUNG_MAX_TAGE` | Höchstdauer einer Anmeldung, Standard 7 |
| `LEERLAUF_STUNDEN` | Abmeldung nach Inaktivität, Standard 8 |
| `EINRICHTUNGS_CODE` | nur für die erste Einrichtung von außerhalb des eigenen Netzes |
| `SCAN_BIND` | Adresse, auf der die Scanner-Freigabe lauscht. Auf einem Server mit öffentlicher Adresse die Adresse im eigenen Netz eintragen |
| `SHOP_INTERN=1` | erlaubt den Shop-Abruf zu einer Adresse im eigenen Netz |
| `UPDATE_TOKEN` | nur für ein privates Repository. Ein Token mit **nur Lesezugriff auf dieses eine Repository** nehmen (fine-grained, Contents: read-only), nie eines mit Schreibrechten |

Die `.env` enthält alle Geheimnisse. Sie gehört nur root: `chmod 600 .env`.

## Was du selbst tun musst

- **Updates einspielen**, auch die des Betriebssystems. Das Installationsskript für den LXC-Container schaltet die automatischen Sicherheitsupdates von Debian und Ubuntu ein.
- **Sicherungen** liegen unverschlüsselt in `/var/backups/steuy` und sind nur für root lesbar. Kopien außer Haus solltest du verschlüsseln.
- **Den `SECRET_KEY` geheim halten.** Wer ihn kennt, kann sich als Admin ausgeben und gespeicherte Zugangsdaten lesen. Er sollte mindestens 32 zufällige Zeichen haben.
- **Verlorenes Gerät oder Verdacht auf fremden Zugriff:** Passwort ändern (meldet alle Geräte ab), unter *Profil* die Passkeys prüfen, als Admin unter *Einstellungen → Nutzer* das Konto zurücksetzen oder deaktivieren. Das Änderungsprotokoll zeigt, was passiert ist.

## Eine Lücke gefunden?

Bitte nicht als öffentliches Issue melden, sondern auf GitHub über den Reiter „Security“ und dort „Report a vulnerability“.
