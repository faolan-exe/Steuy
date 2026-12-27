#!/bin/sh
# Richtet nginx vor steuy ein und bringt eine bestehende Einrichtung auf den aktuellen Stand.
# Als root ausführen:  sh scripts/webserver-einrichten.sh
# Das Installationsskript (lxc-installieren.sh) und jedes Update rufen es selbst auf.
#
# Was es einstellt (alles in Dateien, die bei jedem Lauf neu geschrieben werden):
#   - Echte Adresse der Besucher: Steht ein Reverse Proxy aus dem eigenen Netz davor (z. B.
#     Nginx Proxy Manager), gilt die Adresse, die er meldet. Ohne das sähe steuy alle Besucher
#     unter der Adresse des Proxys, und eine Anmeldesperre träfe alle zugleich.
#   - HTTPS eines solchen Proxys wird an steuy weitergegeben (für Passkeys und sichere Cookies).
#   - Bremse gegen Durchprobieren: wenige Anmeldeversuche je Minute und Adresse.
#   - Kleine Anfragen als Standard (2 MB), große nur auf den Upload-Seiten.
#   - Der Schlüssel aus Kundenlinks (/k/…) steht nicht im Zugriffsprotokoll.
#
# Die eigene Seite (sites-available/steuy) mit server_name und Zertifikat bleibt erhalten. Nur
# der Teil, der an steuy weiterleitet, wird durch eine Zeile "include" ersetzt.
set -eu

NGINX="${NGINX_ORDNER:-/etc/nginx}"
NGINX_BIN="${NGINX_BIN:-nginx}"
ZIEL="${ZIEL:-$(cd "$(dirname "$0")/.." && pwd)}"
APP="${STEUY_APP:-127.0.0.1:8000}"
PORT="${STEUY_PORT:-80}"
PROTOKOLL="${NGINX_PROTOKOLL:-/var/log/nginx/access.log}"
SEITE="$NGINX/sites-available/steuy"
ALLGEMEIN="$NGINX/conf.d/steuy.conf"
WEITER="$NGINX/snippets/steuy-weiterleitung.conf"
ORTE="$NGINX/snippets/steuy-app.conf"
STAND=1 # bei jeder Änderung an diesem Skript erhöhen (app/domain/update.py: WEBSERVER_STAND)

fehler() {
    echo "FEHLER: $1" >&2
    exit 1
}

eigene_einrichtung() {
    echo "HINWEIS: $SEITE ist eine eigene Einrichtung und bleibt unverändert." >&2
    echo "         Für den Schutz die Datei umbenennen und dieses Skript noch einmal starten:" >&2
    echo "         Es legt dann eine neue Seite an, in die du server_name und Zertifikat" >&2
    echo "         wieder einträgst. Siehe docs/sicherheit.md, Abschnitt „Webserver“." >&2
    merke_stand eigen
    exit 3
}

# Für die App: Sie zeigt einen Hinweis, wenn der Webserver älter eingerichtet ist als nötig.
# Der Ordner update/ ist für die App beschreibbar. Deshalb nie dort hinein schreiben, sondern
# die Datei im eigenen Arbeitsordner anlegen und verschieben: mv -T ersetzt einen dort
# untergeschobenen Link, statt ihm zu folgen (sonst überschriebe root eine fremde Datei).
merke_stand() { # Stand
    if [ -d "$ZIEL/update" ] && [ ! -L "$ZIEL/update" ] && mv --version > /dev/null 2>&1; then
        printf '%s\n' "$1" > "$SICHER/webserver-stand"
        chmod 644 "$SICHER/webserver-stand"
        [ -d "$ZIEL/update/webserver-stand" ] && [ ! -L "$ZIEL/update/webserver-stand" ] &&
            rm -rf -- "$ZIEL/update/webserver-stand"
        mv -fT "$SICHER/webserver-stand" "$ZIEL/update/webserver-stand" 2> /dev/null || true
    fi
    return 0
}

command -v "$NGINX_BIN" > /dev/null 2>&1 || fehler "nginx ist nicht installiert."
mkdir -p "$NGINX/conf.d" "$NGINX/snippets" "$NGINX/sites-available" "$NGINX/sites-enabled"

SICHER="$(mktemp -d)"
trap 'rm -rf "$SICHER"' EXIT
for datei in "$SEITE" "$ALLGEMEIN" "$WEITER" "$ORTE" "$NGINX/conf.d/steuy-demo.conf"; do
    [ -f "$datei" ] && cp -p "$datei" "$SICHER/$(echo "$datei" | tr '/' '_')"
done
STANDARD_ENTFERNT=""
LINK_ANGELEGT=""
zurueck() {
    for datei in "$SEITE" "$ALLGEMEIN" "$WEITER" "$ORTE" "$NGINX/conf.d/steuy-demo.conf"; do
        alt="$SICHER/$(echo "$datei" | tr '/' '_')"
        if [ -f "$alt" ]; then cp -p "$alt" "$datei"; else rm -f "$datei"; fi
    done
    # Auch die Verknüpfungen wie vorher, sonst zeigte eine ins Leere und nginx startete nicht
    [ -n "$LINK_ANGELEGT" ] && rm -f "$NGINX/sites-enabled/steuy"
    [ -n "$STANDARD_ENTFERNT" ] &&
        ln -sf "$NGINX/sites-available/default" "$NGINX/sites-enabled/default"
    return 0
}

# ---------- 1. Allgemeines (gilt für den ganzen Webserver) ----------
cat > "$ALLGEMEIN" << 'EOF'
# steuy: von scripts/webserver-einrichten.sh geschrieben, wird bei jedem Update ersetzt.

# Eigenes Netz: Nur von hier darf ein vorgeschalteter Reverse Proxy Angaben machen.
geo $realip_remote_addr $steuy_netz_intern {
    default 0;
    10.0.0.0/8 1;
    172.16.0.0/12 1;
    192.168.0.0/16 1;
    127.0.0.0/8 1;
    100.64.0.0/10 1;
    ::1/128 1;
    fc00::/7 1;
}

# HTTPS eines Reverse Proxys aus dem eigenen Netz gilt, sonst das Schema dieser Verbindung.
map "$steuy_netz_intern:$http_x_forwarded_proto" $steuy_schema {
    default $scheme;
    "1:https" https;
}

# Bremsen je Absender. Bei IPv6 zählt das Netz eines Anschlusses (die ersten vier Blöcke),
# sonst hätte ein einzelner Anschluss beliebig viele Adressen. Anmeldeversuche (nur
# abgeschickte Formulare) zählen eigens.
map $remote_addr $steuy_absender {
    default $remote_addr;
    "~^(?<steuy_netz>(?:[0-9a-f]{1,4}:){4})" $steuy_netz;
}
map $request_method $steuy_absender_post {
    default "";
    POST $steuy_absender;
}
limit_req_zone $steuy_absender_post zone=steuy_anmeldung:10m rate=20r/m;
limit_req_zone $steuy_absender zone=steuy_allgemein:10m rate=30r/s;
limit_conn_zone $steuy_absender zone=steuy_verbindungen:10m;

# Der Schlüssel eines Kundenlinks gehört nicht ins Protokoll.
map $request_uri $steuy_adresse {
    default $request_uri;
    "~^/k/[^/?]+(?<steuy_rest>.*)$" "/k/***$steuy_rest";
}
log_format steuy '$remote_addr - [$time_local] "$request_method $steuy_adresse" '
                 '$status $body_bytes_sent "$http_user_agent"';
EOF

# ---------- 2. Weiterleitung an die App ----------
cat > "$WEITER" << EOF
# steuy: von scripts/webserver-einrichten.sh geschrieben, wird bei jedem Update ersetzt.
proxy_pass http://$APP;
proxy_http_version 1.1;
proxy_set_header Host \$host;
proxy_set_header X-Real-IP \$remote_addr;
# Nur die geprüfte Adresse weitergeben, nie eine vom Besucher mitgeschickte Liste
proxy_set_header X-Forwarded-For \$remote_addr;
proxy_set_header X-Forwarded-Proto \$steuy_schema;
proxy_read_timeout 120s;
EOF

# Zugriffsprotokoll: mit NGINX_PROTOKOLL=off ganz aus. Eine frühere Wahl „aus“ bleibt bei
# Updates erhalten.
if [ "$PROTOKOLL" = "off" ] || grep -q '^access_log off;' "$ORTE" 2> /dev/null; then
    PROTOKOLLZEILE="access_log off;"
else
    PROTOKOLLZEILE="access_log $PROTOKOLL steuy;"
fi
cat > "$ORTE" << EOF
# steuy: von scripts/webserver-einrichten.sh geschrieben, wird bei jedem Update ersetzt.
# Eingebunden in den server-Block der Seite (sites-available/steuy).

# Echte Adresse der Besucher: Meldet ein Proxy aus dem eigenen Netz, für wen er fragt, gilt
# diese Adresse. Von außen lässt sich das nicht vortäuschen, dort gilt immer der Absender.
# Steht hier (im server-Block) und nicht für den ganzen Webserver: So stört es keine anderen
# Seiten und keine vorhandene Einstellung.
set_real_ip_from 10.0.0.0/8;
set_real_ip_from 172.16.0.0/12;
set_real_ip_from 192.168.0.0/16;
set_real_ip_from 127.0.0.0/8;
set_real_ip_from 100.64.0.0/10;
set_real_ip_from ::1/128;
set_real_ip_from fc00::/7;
real_ip_header X-Forwarded-For;
real_ip_recursive on;
server_tokens off;

$PROTOKOLLZEILE
client_max_body_size 2m;
limit_req_status 429;
limit_conn_status 429;
limit_conn steuy_verbindungen 40;

location / {
    limit_req zone=steuy_allgemein burst=90 nodelay;
    include snippets/steuy-weiterleitung.conf;
}

# Stile, Skripte, Bilder: ohne Bremse
location /static/ {
    include snippets/steuy-weiterleitung.conf;
}

# Anmeldung mit Passwort, Code und Passkey: wenige Versuche je Minute und Adresse
location /anmelden {
    limit_req zone=steuy_anmeldung burst=10 nodelay;
    limit_req zone=steuy_allgemein burst=90 nodelay;
    include snippets/steuy-weiterleitung.conf;
}

# Kundenlinks: Postleitzahl und Entscheidung lassen sich nicht schnell durchprobieren
location /k/ {
    limit_req zone=steuy_anmeldung burst=10 nodelay;
    limit_req zone=steuy_allgemein burst=90 nodelay;
    include snippets/steuy-weiterleitung.conf;
}

# Uploads: Belege, Lexware-Import, Zahlungsnachweis (steuy selbst prüft Anmeldung und Größe)
location ~ ^/(belege/hochladen|import/(archiv|zuordnen|ausfuehren)|rechnungen/[0-9]+/zahlungen)$ {
    client_max_body_size 100m;
    limit_req zone=steuy_allgemein burst=90 nodelay;
    include snippets/steuy-weiterleitung.conf;
}
location = /einstellungen/drucklayout/logo {
    client_max_body_size 6m;
    limit_req zone=steuy_allgemein burst=90 nodelay;
    include snippets/steuy-weiterleitung.conf;
}
EOF

# Alte Demo-Zusätze, die jetzt hier stehen, entfernen (sonst doppelt und nginx startet nicht)
DEMO="$NGINX/conf.d/steuy-demo.conf"
if [ -f "$DEMO" ]; then
    grep -v -e 'steuy_proto' -e 'set_real_ip_from' -e 'real_ip_header' "$DEMO" > "$DEMO.neu" || true
    mv "$DEMO.neu" "$DEMO"
fi

# ---------- 3. Die Seite selbst ----------
if [ ! -f "$SEITE" ]; then
    cat > "$SEITE" << EOF
# steuy: nginx leitet an die App im Container weiter (nur lokal auf Port 8000).
# HTTPS und eine Domain richtest du später mit certbot ein, siehe docs/lxc.md.
# Diese Datei gehört dir: server_name und Zertifikat bleiben bei Updates erhalten.
server {
    listen $PORT default_server;
    server_name _;

    include snippets/steuy-app.conf;
}
EOF
    if [ -e "$NGINX/sites-enabled/default" ] || [ -L "$NGINX/sites-enabled/default" ]; then
        rm -f "$NGINX/sites-enabled/default"
        STANDARD_ENTFERNT=ja
    fi
    [ -e "$NGINX/sites-enabled/steuy" ] || LINK_ANGELEGT=ja
    ln -sf "$SEITE" "$NGINX/sites-enabled/steuy"
    echo "    Webserver eingerichtet."
elif grep -q 'include snippets/steuy-app.conf;' "$SEITE"; then
    echo "    Webserver ist auf dem aktuellen Stand."
elif grep -q "proxy_pass http://$APP;" "$SEITE"; then
    # Ältere Einrichtung: Der Block "location / { … }" und die Blöcke geo/map wandern in die
    # Dateien oben. Alles andere (server_name, Zertifikat von certbot) bleibt, wie es ist.
    awk '
        /^[ \t]*(geo|map)[ \t].*steuy_(netz_intern|schema)/ { weg = 1 }
        /^[ \t]*location[ \t]+\/[ \t]*\{/ && !ersetzt { weg = 1; ort = 1 }
        weg {
            if ($0 ~ /^[ \t]*\}/) {
                weg = 0
                if (ort) { print "    include snippets/steuy-app.conf;"; ort = 0; ersetzt = 1 }
            }
            next
        }
        /^[ \t]*client_max_body_size[ \t]/ { next }
        /^[ \t]*limit_req[ \t]+zone=steuy_demo/ { next }
        /^[ \t]*access_log[ \t]+off;/ { next }
        /^[ \t]*# (Belege hochladen: steuy erlaubt|Steht ein Reverse Proxy mit Zertifikat davor|sein X-Forwarded-Proto\.|Nur Anfragen aus dem eigenen Netz)/ { next }
        { print }
    ' "$SEITE" > "$SEITE.neu"
    if grep -q "proxy_pass http://$APP;" "$SEITE.neu"; then
        # Mehr als ein Block leitet an steuy weiter (z. B. je einer für Port 80 und 443). Nur
        # einen davon umzustellen ließe den anderen ohne Schutz und ohne Upload-Größen.
        rm -f "$SEITE.neu"
        zurueck
        eigene_einrichtung
    elif grep -q 'include snippets/steuy-app.conf;' "$SEITE.neu"; then
        cat "$SEITE.neu" > "$SEITE"
        rm -f "$SEITE.neu"
        echo "    Webserver auf den aktuellen Stand gebracht (server_name und Zertifikat bleiben)."
    else
        rm -f "$SEITE.neu"
        zurueck
        fehler "Die nginx-Seite $SEITE ließ sich nicht umstellen. Siehe docs/sicherheit.md, Abschnitt „Webserver“."
    fi
else
    zurueck
    eigene_einrichtung
fi

# ---------- 4. Prüfen, sonst alten Stand zurück ----------
if ! "$NGINX_BIN" -t > "$SICHER/pruefung.log" 2>&1; then
    cat "$SICHER/pruefung.log" >&2
    zurueck
    fehler "Die neue nginx-Einstellung ist fehlerhaft, der alte Stand ist wiederhergestellt."
fi

# Für die App: Sie zeigt einen Hinweis, wenn der Webserver älter eingerichtet ist als nötig
merke_stand "$STAND"

if [ "${NGINX_NEU_LADEN:-1}" = "1" ]; then
    systemctl enable nginx > /dev/null 2>&1 || true
    systemctl reload nginx 2> /dev/null || systemctl restart nginx
fi
