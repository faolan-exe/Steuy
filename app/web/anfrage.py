"""Wie groß eine Anfrage sein darf.

Ohne Grenze nimmt jede Seite 100 MB an, auch die Anmeldung und das Kundenportal, und liest sie
ein, bevor überhaupt geprüft ist, wer fragt. Deshalb gilt: Wer nicht angemeldet ist, darf nur
kleine Anfragen schicken. Angemeldet sind große Uploads erlaubt, aber nur auf den Seiten, die
wirklich Dateien annehmen.
"""

from flask import Request, current_app
from flask_login import current_user

MB = 1024 * 1024
STANDARD = 1 * MB  # Formulare, auch lange Rechnungen mit vielen Positionen
# Endpunkt → Höchstgröße für angemeldete Nutzer
UPLOADS = {
    "belege.hochladen": 100 * MB,  # mehrere Belege à 20 MB auf einmal
    "importieren.archiv": 100 * MB,  # Lexware-Export als ZIP
    "importieren.zuordnen": 25 * MB,  # CSV-Listen
    "importieren.ausfuehren": 35 * MB,  # dieselbe Liste, als Text im Formular (größer kodiert)
    "rechnungen.zahlung_erfassen": 25 * MB,  # Zahlungsnachweis bis 20 MB
    "einstellungen.drucklayout_logo": 5 * MB,
}


class Anfrage(Request):
    @property
    def max_content_length(self) -> int | None:
        grenze = STANDARD
        try:
            # Über den Loader, nicht nur das Cookie: Eine abgelaufene oder widerrufene Sitzung
            # (z. B. eines früheren Mitarbeiters) bekommt keine großen Uploads mehr.
            if (self.endpoint or "") in UPLOADS and current_user.is_authenticated:
                grenze = UPLOADS[self.endpoint]
            # Eine kleinere Grenze aus der Konfiguration gilt weiter (Demo, Tests)
            konfig = current_app.config.get("MAX_CONTENT_LENGTH")
        except RuntimeError:  # außerhalb einer Anfrage
            konfig = None
        return min(grenze, konfig) if konfig else grenze

    @max_content_length.setter
    def max_content_length(self, _wert: int | None) -> None:
        raise AttributeError("Die Größe regelt app/web/anfrage.py.")

    @property
    def max_form_memory_size(self) -> int | None:
        # Formularfelder ohne Datei: Flask erlaubt 500 kB. Der CSV-Import schickt die Datei im
        # zweiten Schritt als Feld mit, dort gilt dieselbe Grenze wie für die Anfrage.
        if (self.endpoint or "") == "importieren.ausfuehren":
            return self.max_content_length
        return 500_000

    @max_form_memory_size.setter
    def max_form_memory_size(self, _wert: int | None) -> None:
        raise AttributeError("Die Größe regelt app/web/anfrage.py.")
