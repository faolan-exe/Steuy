# Betrieb von steuy: Installation mit Docker, Sicherung und Wiederherstellung

Datenbank und Ablage (`ABLAGE_VERZEICHNIS`, Rechnungs-PDFs und Belege) gehören zusammen. Sie werden immer gemeinsam gesichert und gemeinsam wiederhergestellt, sonst passen Buchungen und Dateien nicht zusammen.

## Betrieb mit Docker (empfohlen)

Auf einem Proxmox-Server geht es am einfachsten in einem LXC-Container, siehe [lxc.md](lxc.md).

Voraussetzung: ein Server oder Rechner mit Docker und Docker Compose. Alles Weitere bringt das Image mit (PDF-Erzeugung, Texterkennung, Datenbank-Migrationen).

### Einrichten

```sh
git clone https://github.com/faolan-exe/Steuy.git steuy && cd steuy
(umask 077 && printf 'SECRET_KEY=%s\nPOSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 32)" "$(openssl rand -hex 16)" > .env)
docker compose up -d --build
```

Danach `http://127.0.0.1:8000` öffnen und den Einrichtungsassistenten durchlaufen.

- `SECRET_KEY` und `POSTGRES_PASSWORD` **nie ändern und gut aufheben** (z. B. im Passwortmanager). Mit einem anderen `SECRET_KEY` lassen sich die Zwei-Faktor-Einstellungen nicht mehr lesen.
- Daten liegen in den Docker-Volumes `pgdaten` (Datenbank) und `ablage` (PDFs, Belege). `docker compose down -v` löscht sie, also nie mit `-v` aufrufen.
- Weitere Einstellungen in der `.env`: `PORT` (Standard 8000), `WEB_WORKER` (Standard 2), `TEXTERKENNUNG=0` zum Abschalten der Texterkennung.

### Von außen erreichbar machen (HTTPS)

Der Container lauscht nur auf `127.0.0.1`. Für den Zugriff aus dem Internet gehört ein Reverse Proxy mit HTTPS davor, z. B. Caddy:

```
buchhaltung.example.de {
    reverse_proxy 127.0.0.1:8000
}
```

Dann in der `.env` ergänzen und neu starten (`docker compose up -d`):

```
PROXY_ANZAHL=1
BASIS_URL=https://buchhaltung.example.de
```

Das Cookie der Anmeldung geht über https automatisch nur verschlüsselt. Was sonst dazugehört, steht in [steuy sicher im Internet betreiben](sicherheit.md).

### Von außen nur über HTTPS

steuy antwortet Anfragen aus dem Internet nur, wenn sie verschlüsselt (`https://`) ankommen. Wer von außen `http://` aufruft, bekommt eine kurze Erklärseite, sonst nichts: kein Anmeldeformular, keine Rechnung, kein Kundenlink. Abgeschickte Formulare werden abgelehnt. Ist in der `.env` eine öffentliche Adresse mit `https://` eingetragen (`BASIS_URL`), leitet steuy Seitenaufrufe automatisch dorthin um.

Im **eigenen Netz** geht es ohne HTTPS weiter: Als eigenes Netz zählen die privaten Adressbereiche (`10.x`, `172.16–31.x`, `192.168.x`, IPv6 `fc00::/7`), localhost und der Bereich `100.64.0.0/10`, den Tailscale und viele VPNs nutzen.

| Einstellung in der `.env` | Wirkung |
|---|---|
| `INTERNE_NETZE=203.0.113.0/24` | weitere Netze, die als eigenes Netz gelten, durch Komma getrennt (z. B. ein VPN mit öffentlichen Adressen) |
| `NUR_HTTPS_VON_AUSSEN=0` | schaltet die Sperre ab, nicht empfohlen |

**Wichtig:** Damit steuy erkennt, woher ein Besucher kommt, muss `PROXY_ANZAHL` zum Aufbau passen. Bei der Installation mit `lxc-installieren.sh` oder dem Proxmox-Skript stimmt das schon (nginx im Container, `PROXY_ANZAHL=1`). Steht davor noch ein weiterer Reverse Proxy mit dem Zertifikat (z. B. Nginx Proxy Manager), muss er `X-Forwarded-For` und `X-Forwarded-Proto` weitergeben. nginx im Container übernimmt daraus die echte Adresse des Besuchers und reicht nur sie an steuy weiter, `PROXY_ANZAHL` bleibt 1. Ob es stimmt, zeigt *Einstellungen → Update* unter „So sieht steuy dich gerade“. Leite nie Port 80 deines Routers direkt auf steuy weiter, sondern nur 443 auf einen Proxy mit Zertifikat. Mehr dazu: [steuy sicher im Internet betreiben](sicherheit.md).

### Update

**Per Knopfdruck in steuy** (*Einstellungen → Update*): steuy zeigt die neue Version mit „Das ist neu“ und „Das wurde behoben“. Erst nach **Updaten** und deiner Bestätigung legt steuy eine Sicherung an, lädt die Version, baut neu und prüft, ob alles läuft. Klappt etwas nicht, läuft automatisch die bisherige Version weiter. Von selbst installiert steuy nie etwas.

Bei der Installation mit `lxc-installieren.sh` ist das schon eingerichtet. Bei einer eigenen Docker-Installation einmalig als root im Ordner von steuy:

```sh
sh scripts/update-dienst-einrichten.sh
```

**Automatisch nach Updates suchen:** steuy fragt einmal am Tag bei GitHub nach der neuesten Versionsnummer, sobald jemand mit Einstellungsrecht angemeldet ist. Gibt es eine neue Version, erscheint ein Punkt am Einstellungssymbol und ein Hinweis im Dashboard. Übertragen wird dabei nichts außer der Anfrage selbst. Abschalten unter *Einstellungen → Update → Automatisch nach Updates suchen*. Danach fragt steuy GitHub nur, wenn du selbst auf „Nach Updates suchen“ klickst.

**Von Hand** geht es jederzeit so:

```sh
git pull
docker compose up -d --build
```

Datenbank-Migrationen laufen beim Start automatisch. Vor jedem Update eine Sicherung machen.

### Sicherung und Wiederherstellung

```sh
scripts/docker-sicherung.sh /mnt/sicherung
scripts/docker-wiederherstellen.sh /mnt/sicherung/steuy-2026-10-22_020000
```

Das Format ist dasselbe wie bei `scripts/sicherung.sh`, Sicherungen lassen sich also zwischen Docker- und Direktinstallation umziehen. Für eine tägliche Sicherung per Cron (im Projektordner):

```
0 2 * * * cd /opt/steuy && scripts/docker-sicherung.sh /mnt/sicherung >> /var/log/steuy-sicherung.log 2>&1
```

Die Sicherung gehört zusätzlich auf einen anderen Rechner oder Speicher.

## Ohne Docker

Für eine Installation direkt auf dem Server (Python, PostgreSQL, Pango und Tesseract selbst installiert):

### Sicherung

```sh
set -a; . ./.env; set +a
scripts/sicherung.sh /mnt/sicherung
```

Das Skript legt einen Ordner `steuy-JJJJ-MM-TT_HHMMSS` an mit:

- `datenbank.dump` (PostgreSQL, `pg_dump --format=custom`)
- `ablage.tar.gz` (alle Dateien der Ablage)
- `pruefsummen.txt` (SHA-256 beider Dateien)

Empfehlung: täglich per Cronjob, zusätzlich eine Kopie außer Haus (zweiter Rechner, NAS, verschlüsselter Cloud-Speicher). Aufbewahrungspflicht beachten: Belege 8 Jahre, Bücher und EÜR 10 Jahre.

### Wiederherstellung

```sh
set -a; . ./.env; set +a
scripts/wiederherstellen.sh /mnt/sicherung/steuy-2026-10-21_020000
```

Prüft zuerst die Prüfsummen, ersetzt dann Datenbank und Ablage. Danach `uv run flask db upgrade`, falls die Sicherung älter als die installierte Version ist.

## E-Mail-Versand

Unter Einstellungen → E-Mail den Postausgang (SMTP) des eigenen Postfachs eintragen und mit „Test-Mail senden“ prüfen. Danach haben Rechnungen, Angebote und Mahnungen den Knopf „Per E-Mail senden“: Text und Empfänger sind vorbelegt, das unveränderte PDF hängt an. Jede verschickte Mail (auch Fehlversuche) steht unveränderlich im Versandverlauf der Rechnung.

- Das SMTP-Passwort wird mit dem `SECRET_KEY` verschlüsselt gespeichert.
- Mails gehen von der eingetragenen Absenderadresse raus, Antworten an die E-Mail-Adresse aus den Firmendaten.
- Gmail und Outlook verlangen meist ein App-Passwort statt des normalen Passworts.

**Wöchentliche Zusammenfassung:** Montags ab 7 Uhr (Winterzeit, im Sommer 8 Uhr) bekommt jede Person mit Arbeitsrechten eine Mail, wenn unter „Zu prüfen“ etwas liegt. Abbestellen geht im Profil. Unter Docker erledigt das der Dienst `zeitplan` automatisch. Ohne Docker per Cron, z. B. stündlich:

```
0 * * * * cd /opt/steuy && set -a && . ./.env && set +a && uv run flask erinnerungen
```

Mit `BASIS_URL=https://buchhaltung.example.de` in der `.env` enthält die Mail einen Link zu „Zu prüfen“.

## Gesamtexport

Zusätzlich können Admins unter Einstellungen → Firmendaten alle Daten (CSV je Tabelle) und alle Dateien als ZIP herunterladen. Das ist keine Sicherung zum Zurückspielen, sondern ein lesbarer Export, z. B. für einen Umzug oder die Steuerberatung.

## Unveränderlichkeit

Die Ablage-Dateien sind schreibgeschützt (`0444`) und tragen ihren SHA-256 als Namen. steuy prüft den Hash bei jedem Lesen. Eine veränderte Datei wird als Fehler angezeigt und muss aus der Sicherung zurückgeholt werden.
