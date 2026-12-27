#!/bin/sh
# Läuft im Dienst „vorbereitung“ vor jedem Start von App und Zeitplan, als einziger mit der
# Hauptrolle der Datenbank:
#   1. Tabellen auf den neuesten Stand bringen (Migrationen).
#   2. Die eingeschränkte Rolle für den Betrieb einrichten und ihre Adresse in /laufzeit
#      ablegen. App und Zeitplan lesen sie von dort, das Hauptpasswort bekommen sie nie.
set -eu

flask db upgrade

umask 077
versuch=0
while :; do
    if adresse="$(flask laufzeit-adresse | tail -n 1)" && [ -n "$adresse" ]; then
        break
    fi
    versuch=$((versuch + 1))
    if [ "$versuch" -ge 15 ]; then
        echo "FEHLER: Die Datenbankrolle für den Betrieb ließ sich nicht einrichten." >&2
        exit 1
    fi
    sleep 2
done
case "$adresse" in
    postgresql*) ;;
    *)
        echo "FEHLER: Unerwartete Antwort beim Einrichten der Datenbankrolle." >&2
        exit 1
        ;;
esac
printf '%s\n' "$adresse" > /laufzeit/datenbank.neu
mv -f /laufzeit/datenbank.neu /laufzeit/datenbank
echo "Datenbank ist auf dem neuesten Stand."
