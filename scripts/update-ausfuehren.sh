#!/bin/sh
# Führt ein Update aus, das die App in den Ordner update/ angefragt hat.
# Läuft als root über den systemd-Dienst steuy-update (eingerichtet von update-dienst-einrichten.sh).
# Ablauf: neue Version laden und prüfen, sichern, Code ersetzen, neu bauen, prüfen.
# Klappt etwas nicht, wird der alte Code wiederhergestellt: die Daten bleiben unberührt.
# Den Fortschritt (Schritt x von 6, letzte Ausgabe) schreibt es laufend nach update/status.json,
# die Seite Einstellungen → Update zeigt ihn an. Die Schritte stehen auch in app/domain/update.py.
#
# Zum Testen: UPDATE_QUELLE=/pfad/zu/version.tar.gz nimmt eine lokale Datei statt GitHub.
set -u

ZIEL="${ZIEL:-/opt/steuy}"
UPDATE="$ZIEL/update"
STATUS="$UPDATE/status.json"
SICHERUNG="${SICHERUNG:-/var/backups/steuy}"
ARBEIT="$(mktemp -d /tmp/steuy-update.XXXXXX)"
GESAMT=6
export COMPOSE_BAKE=false
START="$(date +%s)"
trap 'rm -rf "$ARBEIT"' EXIT

cd "$ZIEL" || exit 1
MV_T=""
mv --version > /dev/null 2>&1 && MV_T="-T"

# Text für JSON: ohne Steuerzeichen, Anführungszeichen und Backslashes geschützt, gekürzt
json_text() { printf '%s' "$1" | tr -d '\000-\037' | sed 's/\\/\\\\/g; s/"/\\"/g' | cut -c1-200; }

setze_status() { # Zustand, Schritt-Nr, Schritt, Meldung, letzte Ausgabe
    # Erst im eigenen (root-)Arbeitsordner schreiben, dann verschieben: Der Ordner update/ ist
    # für die App beschreibbar. Ein dort untergeschobener Symlink darf root nicht dazu bringen,
    # eine fremde Datei zu überschreiben (mv ersetzt den Link selbst, statt ihm zu folgen).
    printf '{"zustand":"%s","version":"%s","von":"%s","nr":%s,"gesamt":%s,"schritt":"%s","meldung":"%s","ausgabe":"%s","start":%s,"zeit":%s}\n' \
        "$1" "$(json_text "${TAG:-}")" "$(json_text "${VON:-}")" "${2:-0}" "$GESAMT" \
        "$(json_text "$3")" "$(json_text "$4")" "$(json_text "${5:-}")" "$START" "$(date +%s)" \
        > "$ARBEIT/status.json"
    chmod 644 "$ARBEIT/status.json"
    chown 1000:1000 "$ARBEIT/status.json" 2> /dev/null || true
    # Liegt dort ein Ordner (oder ein Link auf einen), würde mv die Datei hineinlegen statt
    # ihn zu ersetzen. Ordner entfernen, und mit -T (GNU) das Ziel nie als Ordner behandeln.
    [ -d "$STATUS" ] && [ ! -L "$STATUS" ] && rm -rf -- "$STATUS"
    # shellcheck disable=SC2086
    mv -f $MV_T "$ARBEIT/status.json" "$STATUS"
}

NR=0
SCHRITT=""
schritt() { # Nr, Name
    NR="$1"
    SCHRITT="$2"
    echo "==> Schritt $NR von $GESAMT: $SCHRITT"
    setze_status laeuft "$NR" "$SCHRITT" "" ""
}

# Befehl im Hintergrund ausführen und alle 2 Sekunden die letzte Ausgabezeile melden,
# damit man sieht, dass etwas passiert (Bauen dauert mehrere Minuten)
mit_fortschritt() { # Logdatei, Befehl...
    log="$1"
    shift
    : > "$log"
    "$@" > "$log" 2>&1 &
    pid=$!
    while kill -0 "$pid" 2> /dev/null; do
        setze_status laeuft "$NR" "$SCHRITT" "" "$(tail -n 1 "$log" 2> /dev/null)"
        sleep 2
    done
    wait "$pid"
}

scheitern() { # Meldung
    echo "FEHLER: $1" >&2
    setze_status fehlgeschlagen "$NR" "$SCHRITT" "$1" ""
    exit 1
}

# Die Anfrage schreibt die App, also jemand ohne root-Rechte. Sie wird deshalb wie eine fremde
# Eingabe behandelt: nur eine gewöhnliche kleine Datei, nur die ersten Zeichen, ohne
# Steuerzeichen (eine zweite Zeile hätte die Prüfung sonst umgangen), nur die Form vX.Y.Z.
ANFRAGE="$UPDATE/anfrage"
[ -e "$ANFRAGE" ] || [ -L "$ANFRAGE" ] || exit 0
TAG=""
if [ -f "$ANFRAGE" ] && [ ! -L "$ANFRAGE" ]; then
    # Mit Zeitgrenze: Tauscht die App die Datei im letzten Moment gegen eine Pipe, würde das
    # Lesen sonst ewig warten und kein Update käme mehr durch.
    LIES="head -c 200"
    command -v timeout > /dev/null 2>&1 && LIES="timeout 5 head -c 200"
    # Genau ein JSON-Objekt mit genau einer Angabe "version", sonst gilt nichts
    TAG="$($LIES "$ANFRAGE" 2> /dev/null | tr -d '\000-\037\177' |
        grep -E '^ *\{[^{}]*\} *$' | grep -Ev '"version".*"version"' |
        sed -n 's/^[^{}]*{[^{}]*"version" *: *"\([^"]*\)"[^{}]*}[^{}]*$/\1/p')"
fi
rm -rf -- "$ANFRAGE"
case "$TAG" in
    *[!v0-9.]* | "") TAG="" ;;
esac
printf '%s' "$TAG" | grep -Eq '^v[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$' || {
    TAG=""
    scheitern "Ungültige Version in der Anfrage."
}
VON="$(sed -n 's/^VERSION = "\([0-9.]*\)".*/\1/p' app/version.py 2> /dev/null | head -n 1)"

# Nur vorwärts: Eine ältere oder dieselbe Version wird nicht eingespielt. Sonst ließe sich
# steuy auf einen Stand mit bekannten Lücken zurücksetzen oder in einer Schleife neu bauen.
neuer() { # a b: wahr, wenn Version a neuer ist als b
    [ "$1" != "$2" ] &&
        [ "$(printf '%s\n%s\n' "$1" "$2" | sort -t. -k1,1n -k2,2n -k3,3n | tail -n 1)" = "$1" ]
}
if [ -n "$VON" ] && ! neuer "${TAG#v}" "$VON"; then
    scheitern "Version $TAG ist nicht neuer als die installierte ($VON)."
fi

# Einstellungen aus der .env (nur diese beiden Werte)
wert() { sed -n "s/^$1=//p" .env 2> /dev/null | tail -n 1; }
REPO="$(wert UPDATE_REPO)"
REPO="${REPO:-faolan-exe/Steuy}"
TOKEN="$(wert UPDATE_TOKEN)"

schritt 1 "Neue Version laden"
# Nur https (auch bei Weiterleitungen), keine Platzhalter in der Adresse, höchstens 200 MB
CURL_SICHER="-fsSL --globoff --proto =https --proto-redir =https --max-filesize 209715200"
if [ -n "${UPDATE_QUELLE:-}" ]; then
    cp "$UPDATE_QUELLE" "$ARBEIT/neu.tar.gz" || scheitern "Die Datei $UPDATE_QUELLE fehlt."
elif [ -n "$TOKEN" ]; then
    mit_fortschritt "$ARBEIT/laden.log" curl $CURL_SICHER -H "Authorization: Bearer $TOKEN" \
        "https://api.github.com/repos/$REPO/tarball/refs/tags/$TAG" -o "$ARBEIT/neu.tar.gz" ||
        scheitern "Die Version $TAG konnte nicht von GitHub geladen werden."
else
    mit_fortschritt "$ARBEIT/laden.log" curl $CURL_SICHER \
        "https://codeload.github.com/$REPO/tar.gz/refs/tags/$TAG" -o "$ARBEIT/neu.tar.gz" ||
        scheitern "Die Version $TAG konnte nicht von GitHub geladen werden."
fi

schritt 2 "Version prüfen"
mkdir "$ARBEIT/neu"
tar -xzf "$ARBEIT/neu.tar.gz" -C "$ARBEIT/neu" --strip-components=1 ||
    scheitern "Die heruntergeladene Datei ist kein gültiges Archiv."
[ -f "$ARBEIT/neu/docker-compose.yml" ] && [ -f "$ARBEIT/neu/app/version.py" ] ||
    scheitern "Das Archiv enthält kein steuy."
NEU="$(sed -n 's/^VERSION = "\([0-9.]*\)".*/\1/p' "$ARBEIT/neu/app/version.py" | head -n 1)"
[ "v$NEU" = "$TAG" ] || scheitern "Das Archiv enthält Version $NEU, erwartet war $TAG."

schritt 3 "Sicherung anlegen"
mkdir -p "$SICHERUNG"
mit_fortschritt "$ARBEIT/sicherung.log" scripts/docker-sicherung.sh "$SICHERUNG" ||
    scheitern "Die Sicherung ist fehlgeschlagen, deshalb wurde nicht aktualisiert."
DATEN="$(sed -n 's/^Sicherung fertig: //p' "$ARBEIT/sicherung.log" | tail -n 1)"

schritt 4 "Programm ersetzen"
ALT="$SICHERUNG/programm-vor-$TAG.tar.gz"
(umask 077 && tar -czf "$ALT" --exclude=./update --exclude=./.env .) ||
    scheitern "Der alte Programmstand konnte nicht gesichert werden."
# Nur die letzten fünf Programmstände behalten (die Datensicherungen bleiben unberührt)
# shellcheck disable=SC2012
ls -1t "$SICHERUNG"/programm-vor-*.tar.gz 2> /dev/null | tail -n +6 | while read -r alt_stand; do
    rm -f -- "$alt_stand"
done
for d in app tests docs scripts migrations .github .githooks .claude; do rm -rf "./$d"; done
cp -a "$ARBEIT/neu/." "$ZIEL/" || scheitern "Kopieren fehlgeschlagen (alter Stand liegt in $ALT)."

gesund() { # Antwortet steuy? Bis zu eine Minute warten
    for _ in 1 2 3 4 5 6 7 8 9 10 11 12; do
        curl -fsS "http://127.0.0.1:${PORT_PRUEFEN:-8000}/gesund" > /dev/null 2>&1 && return 0
        sleep "${PAUSE_PRUEFEN:-5}"
    done
    return 1
}

schritt 5 "Neu bauen und starten"
# --pull holt beim Bauen das aktuelle Grundsystem, damit dessen Sicherheitsupdates ankommen
if ! mit_fortschritt "$ARBEIT/bauen.log" docker compose build --pull ||
    ! mit_fortschritt "$ARBEIT/bauen.log" docker compose up -d --wait; then
    SCHRITT="Fehler, alter Stand wird wiederhergestellt"
    setze_status laeuft "$NR" "$SCHRITT" "" "$(tail -n 1 "$ARBEIT/bauen.log")"
    for d in app tests docs scripts migrations .github .githooks .claude; do rm -rf "./$d"; done
    tar -xzf "$ALT" -C "$ZIEL"
    if docker compose up -d --build --wait > "$ARBEIT/zurueck.log" 2>&1 && gesund; then
        scheitern "Das Starten der neuen Version schlug fehl, die alte läuft wieder. Siehe docker compose logs."
    fi
    # Die alte Version startet nicht: Die neue hat die Datenbank schon auf ihren Stand
    # gebracht, damit kann die alte nichts anfangen. Dann den Datenstand von vor dem Update
    # zurückspielen. Er wurde in diesem Lauf gesichert, seitdem war steuy nicht benutzbar.
    SCHRITT="Datenstand von vor dem Update wird zurückgespielt"
    setze_status laeuft "$NR" "$SCHRITT" "" "$(tail -n 1 "$ARBEIT/zurueck.log")"
    if [ -n "${DATEN:-}" ] && [ -d "$DATEN" ] &&
        scripts/docker-wiederherstellen.sh "$DATEN" > "$ARBEIT/daten.log" 2>&1 &&
        docker compose up -d --wait >> "$ARBEIT/daten.log" 2>&1 && gesund; then
        scheitern "Das Starten der neuen Version schlug fehl. Die alte läuft wieder, mit dem Datenstand von vor dem Update."
    fi
    scheitern "Die neue Version startet nicht, und die alte ließ sich nicht wiederherstellen. Daten: ${DATEN:-$SICHERUNG}, Programm: $ALT. Siehe docker compose logs."
fi

schritt 6 "Neue Version prüfen"
ok=""
gesund && ok=ja
[ -n "$ok" ] || scheitern "Die neue Version antwortet nicht. Alter Stand: $ALT, Daten: $SICHERUNG."

# Webserver (nginx) auf den Stand der neuen Version bringen: Schutz vor Durchprobieren und zu
# großen Anfragen. Scheitert das, läuft steuy trotzdem, die App zeigt dann einen Hinweis.
if [ -f "${NGINX_ORDNER:-/etc/nginx}/sites-available/steuy" ] && [ -f scripts/webserver-einrichten.sh ]; then
    ZIEL="$ZIEL" sh scripts/webserver-einrichten.sh ||
        echo "HINWEIS: Der Webserver ließ sich nicht umstellen (sh scripts/webserver-einrichten.sh)."
elif [ -n "$MV_T" ]; then
    # Kein nginx von steuy auf diesem Rechner: Dann zeigt die App auch keinen Hinweis dazu
    printf 'kein\n' > "$ARBEIT/webserver-stand"
    chmod 644 "$ARBEIT/webserver-stand"
    [ -d "$UPDATE/webserver-stand" ] && [ ! -L "$UPDATE/webserver-stand" ] &&
        rm -rf -- "$UPDATE/webserver-stand"
    mv -f -T "$ARBEIT/webserver-stand" "$UPDATE/webserver-stand" 2> /dev/null || true
fi
NR=$GESAMT
setze_status fertig "$GESAMT" "Fertig" "Aktualisiert auf $TAG" ""
echo "==> Fertig: $TAG"
