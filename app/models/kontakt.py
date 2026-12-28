from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.domain.skonto import prozent_text
from app.domain.stammdaten import anzeigename
from app.extensions import db


class Kontakt(db.Model):
    """Kunde und/oder Lieferant."""

    __tablename__ = "kontakt"
    __table_args__ = (
        CheckConstraint("art IN ('firma', 'person')", name="kontakt_art_gueltig"),
        CheckConstraint("ist_kunde OR ist_lieferant", name="kontakt_kunde_oder_lieferant"),
        CheckConstraint(
            "NOT ist_kunde OR kundennummer IS NOT NULL", name="kontakt_kunde_hat_nummer"
        ),
        CheckConstraint(
            "NOT ist_lieferant OR lieferantennummer IS NOT NULL",
            name="kontakt_lieferant_hat_nummer",
        ),
        CheckConstraint(
            "(art = 'firma' AND firmenname IS NOT NULL) "
            "OR (art = 'person' AND nachname IS NOT NULL)",
            name="kontakt_hat_namen",
        ),
        CheckConstraint(
            "(rabatt_bp IS NULL OR rabatt_bp BETWEEN 0 AND 10000) "
            "AND (zahlungsziel_tage IS NULL OR zahlungsziel_tage BETWEEN 0 AND 365) "
            "AND ((skonto_bp IS NULL) = (skonto_tage IS NULL))",
            name="kontakt_konditionen",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    art: Mapped[str] = mapped_column(String(10))
    firmenname: Mapped[str | None] = mapped_column(String(200))
    anrede: Mapped[str | None] = mapped_column(String(30))
    vorname: Mapped[str | None] = mapped_column(String(100))
    nachname: Mapped[str | None] = mapped_column(String(100))
    ist_kunde: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)
    ist_lieferant: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)
    kundennummer: Mapped[int | None] = mapped_column(Integer, unique=True)
    lieferantennummer: Mapped[int | None] = mapped_column(Integer, unique=True)
    adresszusatz: Mapped[str | None] = mapped_column(String(200))
    strasse: Mapped[str | None] = mapped_column(String(200))
    plz: Mapped[str | None] = mapped_column(String(10))
    ort: Mapped[str | None] = mapped_column(String(100))
    land: Mapped[str] = mapped_column(String(100), server_default="Deutschland")
    email: Mapped[str | None] = mapped_column(String(254))
    telefon: Mapped[str | None] = mapped_column(String(50))
    steuernummer: Mapped[str | None] = mapped_column(String(30))
    # Leitweg-ID oder Käuferreferenz: Mit ihr wird die E-Rechnung zur XRechnung (Behörden)
    leitweg_id: Mapped[str | None] = mapped_column(String(46))
    ust_idnr: Mapped[str | None] = mapped_column(String(20))
    notiz: Mapped[str | None] = mapped_column(Text)
    # Unsere Kundennummer bei diesem Lieferanten
    kundennummer_extern: Mapped[str | None] = mapped_column(String(50))
    gln: Mapped[str | None] = mapped_column(String(13))
    tags: Mapped[list[str]] = mapped_column(ARRAY(String(40)), server_default="{}", default=list)
    # Abweichende Lieferadresse, steht auf dem Lieferschein
    liefer_name: Mapped[str | None] = mapped_column(String(200))
    liefer_zusatz: Mapped[str | None] = mapped_column(String(200))
    liefer_strasse: Mapped[str | None] = mapped_column(String(200))
    liefer_plz: Mapped[str | None] = mapped_column(String(10))
    liefer_ort: Mapped[str | None] = mapped_column(String(100))
    liefer_land: Mapped[str | None] = mapped_column(String(100))
    kontoinhaber: Mapped[str | None] = mapped_column(String(200))
    iban: Mapped[str | None] = mapped_column(String(34))
    bic: Mapped[str | None] = mapped_column(String(11))
    # Konditionen: Vorgaben für neue Belege. Leer heißt: wie in den Einstellungen
    rabatt_bp: Mapped[int | None] = mapped_column(Integer)
    zahlungsziel_tage: Mapped[int | None] = mapped_column(Integer)
    skonto_bp: Mapped[int | None] = mapped_column(Integer)
    skonto_tage: Mapped[int | None] = mapped_column(Integer)
    lieferbedingung: Mapped[str | None] = mapped_column(String(300))
    archiviert: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)
    mahnsperre: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)
    # Kundenportal: seit wann es ein Kundenkonto gibt, und ob dieser Kunde keins haben soll
    portal_konto_seit: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    portal_konto_gesperrt: Mapped[bool] = mapped_column(
        Boolean, server_default=false(), default=False
    )
    erstellt_am: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    ansprechpartner: Mapped[list["Ansprechpartner"]] = relationship(
        order_by="Ansprechpartner.position", cascade="all, delete-orphan", lazy="selectin"
    )
    kontaktwege: Mapped[list["Kontaktweg"]] = relationship(
        order_by="Kontaktweg.position", cascade="all, delete-orphan"
    )

    FELDER = (
        "art",
        "firmenname",
        "anrede",
        "vorname",
        "nachname",
        "adresszusatz",
        "strasse",
        "plz",
        "ort",
        "land",
        "email",
        "telefon",
        "steuernummer",
        "ust_idnr",
        "leitweg_id",
        "notiz",
        "kundennummer_extern",
        "gln",
        "tags",
        "liefer_name",
        "liefer_zusatz",
        "liefer_strasse",
        "liefer_plz",
        "liefer_ort",
        "liefer_land",
        "kontoinhaber",
        "iban",
        "bic",
        "rabatt_bp",
        "zahlungsziel_tage",
        "skonto_bp",
        "skonto_tage",
        "lieferbedingung",
    )

    @property
    def name(self) -> str:
        return anzeigename(self.art, self.firmenname, self.vorname, self.nachname)

    @property
    def briefname(self) -> str:
        """Name für die Anschrift im Brief: „Herr Dr. Max Mustermann“ statt „Mustermann, Max“."""
        if self.art == "firma":
            return self.firmenname or ""
        return " ".join(t for t in (self.anrede, self.vorname, self.nachname) if t)

    @property
    def nummer(self) -> int | None:
        return self.kundennummer or self.lieferantennummer

    @property
    def briefzusatz(self) -> str | None:
        """Zeile unter dem Namen: Ansprechpartner, die auf dem Beleg stehen sollen, und der
        Adresszusatz."""
        namen = [a.name for a in self.ansprechpartner if a.auf_beleg]
        return ", ".join(t for t in (*namen, self.adresszusatz) if t)[:200] or None

    @property
    def beleg_email(self) -> str | None:
        """Wohin Belege gehen: an den dafür bestimmten Ansprechpartner, sonst an den Kontakt."""
        eigene = (a.email for a in self.ansprechpartner if a.belege_per_mail and a.email)
        return next(eigene, None) or self.email

    @property
    def mailadressen(self) -> list[tuple[str, str]]:
        """Alle hinterlegten Adressen mit Beschriftung, die für Belege zuerst."""
        alle = [(self.beleg_email, ""), (self.email, self.name)]
        alle += [(a.email, a.name) for a in self.ansprechpartner]
        alle += [(w.wert, w.bezeichnung or self.name) for w in self.kontaktwege if w.art == "email"]
        namen: dict[str, str] = {}
        for adresse, name in alle:
            if adresse:
                namen[adresse] = namen.get(adresse) or name
        return list(namen.items())

    @property
    def hat_lieferadresse(self) -> bool:
        return bool(self.liefer_strasse and self.liefer_ort)

    @property
    def konditionen(self) -> str:
        """Vereinbartes in einer Zeile: „5 % Rabatt · 30 Tage Zahlungsziel“."""
        teile = []
        if self.rabatt_bp:
            teile.append(f"{prozent_text(self.rabatt_bp)} % Rabatt")
        if self.zahlungsziel_tage is not None:
            tage = self.zahlungsziel_tage
            teile.append(
                f"{tage} {'Tag' if tage == 1 else 'Tage'} Zahlungsziel" if tage else "sofort fällig"
            )
        if self.skonto_bp:
            wort = "Tag" if self.skonto_tage == 1 else "Tagen"
            teile.append(
                f"{prozent_text(self.skonto_bp)} % Skonto bei Zahlung in {self.skonto_tage} {wort}"
            )
        if self.lieferbedingung:
            teile.append(self.lieferzeile)
        return " · ".join(teile)

    @property
    def lieferzeile(self) -> str | None:
        """Satz für die Nachbemerkung neuer Belege."""
        return f"Lieferbedingungen: {self.lieferbedingung}" if self.lieferbedingung else None


class Ansprechpartner(db.Model):
    """Person oder Abteilung bei einem Kontakt."""

    __tablename__ = "ansprechpartner"

    id: Mapped[int] = mapped_column(primary_key=True)
    kontakt_id: Mapped[int] = mapped_column(
        ForeignKey("kontakt.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    anrede: Mapped[str | None] = mapped_column(String(30))
    vorname: Mapped[str | None] = mapped_column(String(100))
    nachname: Mapped[str | None] = mapped_column(String(100))
    funktion: Mapped[str | None] = mapped_column(String(100))
    telefon: Mapped[str | None] = mapped_column(String(50))
    email: Mapped[str | None] = mapped_column(String(254))
    auf_beleg: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)
    belege_per_mail: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)

    FELDER = (
        "anrede",
        "vorname",
        "nachname",
        "funktion",
        "telefon",
        "email",
        "auf_beleg",
        "belege_per_mail",
    )

    @property
    def name(self) -> str:
        """„Frau Erika Muster“, ohne Personennamen die Funktion („Buchhaltung“)."""
        if self.vorname or self.nachname:
            return " ".join(t for t in (self.anrede, self.vorname, self.nachname) if t)
        return self.funktion or ""


class Kontaktweg(db.Model):
    """Weitere E-Mail-Adresse, Rufnummer, Webseite oder Social Media eines Kontakts."""

    __tablename__ = "kontaktweg"
    __table_args__ = (
        CheckConstraint(
            "art IN ('email', 'telefon', 'mobil', 'fax', 'web', 'social')", name="kontaktweg_art"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    kontakt_id: Mapped[int] = mapped_column(
        ForeignKey("kontakt.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    art: Mapped[str] = mapped_column(String(10))
    wert: Mapped[str] = mapped_column(String(300))
    bezeichnung: Mapped[str | None] = mapped_column(String(50))

    FELDER = ("art", "wert", "bezeichnung")
    ARTEN = {
        "email": "E-Mail",
        "telefon": "Telefon",
        "mobil": "Mobil",
        "fax": "Fax",
        "web": "Webseite",
        "social": "Social Media",
    }
