#!/bin/sh
# Startpunkt des App-Containers. Die Datenbank hat der Dienst „vorbereitung“ schon auf den
# neuesten Stand gebracht (scripts/docker-vorbereiten.sh), die App meldet sich mit der
# eingeschränkten Rolle an.
set -eu

# Threads statt nur zwei Prozessen: Ein langsamer Upload oder eine Texterkennung hält dann
# nicht alle anderen Anfragen auf. Das Zugriffsprotokoll führt der Webserver davor, hier
# stünden sonst die Schlüssel der Kundenlinks im Klartext. Die Steuerschnittstelle von
# gunicorn braucht einen beschreibbaren Ordner, den es hier nicht gibt.
exec gunicorn \
    --bind 0.0.0.0:8000 \
    --workers "${WEB_WORKER:-2}" \
    --worker-class gthread \
    --threads "${WEB_THREADS:-4}" \
    --timeout 120 \
    --no-control-socket \
    "app:create_app()"
