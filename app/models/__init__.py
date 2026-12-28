"""SQLAlchemy-Modelle. Jedes Modell wird hier importiert, damit Alembic es findet."""

from app.models.anlage import AfaVorgabe, Anlagegut, Nutzungsdauer
from app.models.anmeldeversuch import Anmeldeversuch
from app.models.artikel import Artikel
from app.models.beleg import Beleg, Buchung, BuchungGebuehr, Kategorie
from app.models.benachrichtigung import Benachrichtigung, BenachrichtigungGelesen
from app.models.drucklayout import Drucklayout
from app.models.euer import EuerSummen, EuerZeile, EuerZuordnung
from app.models.gewerbe import Gewerbe
from app.models.jahreszuordnung import Jahreszuordnung
from app.models.kleinunternehmergrenze import Kleinunternehmergrenze
from app.models.kontakt import Ansprechpartner, Kontakt, Kontaktweg
from app.models.kundenlink import Kundenlink
from app.models.mahnung import Mahnstufe, Mahnung, Mahnvorlage
from app.models.nutzer import Nutzer, Wiederherstellungscode
from app.models.passkey import Passkey
from app.models.portal import Kundenanfrage, PortalCode, PortalStand, Zahlungsmeldung
from app.models.protokoll import Protokoll
from app.models.rechnung import (
    BELEGARTEN,
    LEISTUNG_ARTEN,
    Nummernkreis,
    Rechnung,
    Rechnungsposition,
)
from app.models.rollenrecht import Rollenrecht
from app.models.shop import ShopBestellung
from app.models.versand import Versand
from app.models.wiederkehrend import WiederkehrendePosition, WiederkehrendeRechnung
from app.models.zahlung import Skonto, Zahlung

__all__ = [
    "Benachrichtigung",
    "BenachrichtigungGelesen",
    "Kundenanfrage",
    "PortalCode",
    "PortalStand",
    "Zahlungsmeldung",
    "Drucklayout",
    "Kundenlink",
    "AfaVorgabe",
    "Anlagegut",
    "Nutzungsdauer",
    "Anmeldeversuch",
    "BELEGARTEN",
    "LEISTUNG_ARTEN",
    "Artikel",
    "Beleg",
    "Buchung",
    "BuchungGebuehr",
    "EuerSummen",
    "EuerZeile",
    "EuerZuordnung",
    "Gewerbe",
    "Jahreszuordnung",
    "Kategorie",
    "Kleinunternehmergrenze",
    "Ansprechpartner",
    "Kontakt",
    "Kontaktweg",
    "Mahnstufe",
    "Mahnung",
    "Mahnvorlage",
    "Nutzer",
    "Nummernkreis",
    "Passkey",
    "Protokoll",
    "Rechnung",
    "Rechnungsposition",
    "Rollenrecht",
    "ShopBestellung",
    "Skonto",
    "Versand",
    "WiederkehrendePosition",
    "WiederkehrendeRechnung",
    "Wiederherstellungscode",
    "Zahlung",
]
