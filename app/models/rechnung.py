from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    false,
    func,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db

STATUS = ("entwurf", "offen", "teilbezahlt", "bezahlt", "storniert", "angenommen", "abgelehnt")
BELEGARTEN = {
    "rechnung": "Rechnung",
    "angebot": "Angebot",
    "korrektur": "Rechnungskorrektur",
    "lieferschein": "Lieferschein",
}
NUMMERNKREIS = {
    "rechnung": "rechnung",
    "angebot": "angebot",
    "korrektur": "korrektur",
    "lieferschein": "lieferschein",
}
LEISTUNG_ARTEN = {
    "lieferdatum": "Lieferdatum",
    "leistungsdatum": "Leistungsdatum",
    "leistungszeitraum": "Leistungszeitraum",
}


class Nummernkreis(db.Model):
    __tablename__ = "nummernkreis"

    belegart: Mapped[str] = mapped_column(String(30), primary_key=True)
    praefix: Mapped[str] = mapped_column(String(20))
    stellen: Mapped[int] = mapped_column(Integer)
    naechste_nummer: Mapped[int] = mapped_column(Integer)


class Rechnung(db.Model):
    """Ausgangsrechnung. Nach dem Finalisieren unveränderlich (DB-Trigger, ADR 0002)."""

    __tablename__ = "rechnung"
    __table_args__ = (
        CheckConstraint(
            "status IN ('entwurf', 'offen', 'teilbezahlt', 'bezahlt', 'storniert', "
            "'angenommen', 'abgelehnt')",
            name="rechnung_status",
        ),
        CheckConstraint(
            "belegart IN ('rechnung', 'angebot', 'korrektur', 'lieferschein')",
            name="rechnung_belegart",
        ),
        CheckConstraint(
            "belegart <> 'lieferschein' OR bezug_id IS NOT NULL", name="rechnung_lieferschein_bezug"
        ),
        CheckConstraint(
            "belegart <> 'korrektur' OR bezug_id IS NOT NULL", name="rechnung_korrektur_bezug"
        ),
        CheckConstraint(
            "leistung_art IN ('lieferdatum', 'leistungsdatum', 'leistungszeitraum')",
            name="rechnung_leistung_art",
        ),
        CheckConstraint(
            "(status = 'entwurf') = (finalisiert_am IS NULL)", name="rechnung_entwurf_ohne_final"
        ),
        CheckConstraint(
            "finalisiert_am IS NULL OR (nummer IS NOT NULL AND pdf_sha256 IS NOT NULL)",
            name="rechnung_final_vollstaendig",
        ),
        CheckConstraint(
            "(skonto_bp = 0 AND skonto_tage IS NULL) "
            "OR (skonto_bp BETWEEN 1 AND 9999 AND skonto_tage BETWEEN 1 AND 365)",
            name="rechnung_skonto",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    belegart: Mapped[str] = mapped_column(String(20), server_default="rechnung", default="rechnung")
    nummer: Mapped[str | None] = mapped_column(String(30), unique=True)
    # Angebot → daraus erstellte Rechnung, Rechnungskorrektur → stornierte Rechnung,
    # Lieferschein → Rechnung, zu der er gehört
    bezug_id: Mapped[int | None] = mapped_column(ForeignKey("rechnung.id", ondelete="RESTRICT"))
    # Aus welcher wiederkehrenden Rechnung diese Rechnung entstanden ist
    wiederkehrend_id: Mapped[int | None] = mapped_column(
        ForeignKey("wiederkehrende_rechnung.id", ondelete="RESTRICT")
    )
    gueltig_bis: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), server_default="entwurf", default="entwurf")
    kontakt_id: Mapped[int | None] = mapped_column(ForeignKey("kontakt.id", ondelete="RESTRICT"))

    empfaenger_name: Mapped[str | None] = mapped_column(String(200))
    empfaenger_zusatz: Mapped[str | None] = mapped_column(String(200))
    empfaenger_strasse: Mapped[str | None] = mapped_column(String(200))
    empfaenger_plz: Mapped[str | None] = mapped_column(String(10))
    empfaenger_ort: Mapped[str | None] = mapped_column(String(100))
    empfaenger_land: Mapped[str | None] = mapped_column(String(100))

    rechnungsdatum: Mapped[date] = mapped_column(Date)
    leistung_art: Mapped[str] = mapped_column(String(20), default="leistungsdatum")
    leistung_von: Mapped[date | None] = mapped_column(Date)
    leistung_bis: Mapped[date | None] = mapped_column(Date)

    titel: Mapped[str] = mapped_column(String(100), default="Rechnung")
    einleitung: Mapped[str | None] = mapped_column(Text)
    nachbemerkung: Mapped[str | None] = mapped_column(Text)
    hinweis_steuerbefreiung: Mapped[str | None] = mapped_column(Text)
    zahlungsziel_tage: Mapped[int] = mapped_column(Integer, default=14)
    faellig_am: Mapped[date | None] = mapped_column(Date)
    qr_ueberweisung: Mapped[bool] = mapped_column(Boolean, server_default=true(), default=True)
    # Ausgangsbeleg: Rechnung für Verkäufe vor Ort, Kunde nur auf Wunsch (bis 250 € brutto)
    ausgangsbeleg: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)
    # Angebot: Der Kunde muss beim Annehmen im Kundenportal unterschreiben
    unterschrift_verlangt: Mapped[bool] = mapped_column(
        Boolean, server_default=false(), default=False
    )
    # Vereinbartes Skonto: 200 = 2 % bei Zahlung innerhalb von skonto_tage ab Rechnungsdatum
    skonto_bp: Mapped[int] = mapped_column(Integer, server_default="0", default=0)
    skonto_tage: Mapped[int | None] = mapped_column(Integer)
    summe_cent: Mapped[int] = mapped_column(BigInteger, default=0)

    absender: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    pdf_sha256: Mapped[str | None] = mapped_column(String(64))
    # Die E-Rechnung (CII-XML) dazu, falls erzeugt. Liegt auch im PDF eingebettet.
    xml_sha256: Mapped[str | None] = mapped_column(String(64))
    # Darf sich nach dem Finalisieren noch ändern (siehe Trigger), wie der Status.
    mahnsperre: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)
    mahnsperre_grund: Mapped[str | None] = mapped_column(String(200))
    finalisiert_am: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finalisiert_von: Mapped[int | None] = mapped_column(ForeignKey("nutzer.id"))
    erstellt_am: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    positionen: Mapped[list["Rechnungsposition"]] = relationship(
        back_populates="rechnung",
        order_by="Rechnungsposition.position",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    kontakt = relationship("Kontakt")
    bezug: Mapped["Rechnung | None"] = relationship(remote_side=[id])
    # selectin: Listen und Dashboard laden Zahlungen und Mahnungen aller Rechnungen mit je
    # einer Abfrage statt einer pro Rechnung
    zahlungen: Mapped[list["Zahlung"]] = relationship(  # noqa: F821
        back_populates="rechnung", order_by="Zahlung.id", lazy="selectin"
    )

    skonti: Mapped[list["Skonto"]] = relationship(  # noqa: F821
        back_populates="rechnung", order_by="Skonto.id", lazy="selectin"
    )

    versand: Mapped[list["Versand"]] = relationship(  # noqa: F821
        order_by="Versand.gesendet_am.desc()", viewonly=True
    )
    mahnungen: Mapped[list["Mahnung"]] = relationship(  # noqa: F821
        back_populates="rechnung", order_by="Mahnung.stufe", lazy="selectin"
    )

    @property
    def aktive_mahnungen(self) -> list["Mahnung"]:  # noqa: F821
        """Mahnungen ohne die zurückgezogenen: Nur sie zählen für die Mahnstufen."""
        return [m for m in self.mahnungen if m.aktiv]

    @property
    def gesperrt_fuer_mahnungen(self) -> bool:
        return self.mahnsperre or bool(self.kontakt and self.kontakt.mahnsperre)

    @property
    def bezahlt_cent(self) -> int:
        return sum(z.betrag_cent for z in self.zahlungen)

    @property
    def skonto_abgezogen_cent(self) -> int:
        """Beim Zahlungseingang abgezogenes Skonto (kein Geld, mindert nur den offenen Rest)."""
        return sum(s.betrag_cent for s in self.skonti)

    @property
    def offen_cent(self) -> int:
        if not self.ist_rechnung or self.ist_entwurf or self.status == "storniert":
            return 0
        return self.summe_cent - self.bezahlt_cent - self.skonto_abgezogen_cent

    @property
    def hat_skonto(self) -> bool:
        return bool(self.skonto_bp and self.skonto_tage)

    @property
    def skonto_cent(self) -> int:
        """Vereinbartes Skonto in Euro und Cent (0 ohne Skonto)."""
        from app.domain.skonto import skontobetrag

        return skontobetrag(self.summe_cent, self.skonto_bp) if self.hat_skonto else 0

    @property
    def skonto_bis(self) -> date | None:
        from app.domain.skonto import skontofrist

        if not self.hat_skonto or not self.rechnungsdatum:
            return None
        return skontofrist(self.rechnungsdatum, self.skonto_tage)

    @property
    def ueberfaellig(self) -> bool:
        """Rechnung mit offenem Betrag nach dem Fälligkeitsdatum."""
        return (
            self.belegart == "rechnung"
            and self.status in ("offen", "teilbezahlt")
            and self.faellig_am is not None
            and self.faellig_am < date.today()
        )

    @property
    def abgelaufen(self) -> bool:
        """Offenes Angebot nach dem Gültigkeitsdatum."""
        return (
            self.belegart == "angebot"
            and self.status == "offen"
            and self.gueltig_bis is not None
            and self.gueltig_bis < date.today()
        )

    @property
    def ist_entwurf(self) -> bool:
        return self.status == "entwurf"

    @property
    def anzeige_nummer(self) -> str:
        return self.nummer or "Entwurf"

    @property
    def belegname(self) -> str:
        return BELEGARTEN[self.belegart]

    @property
    def ist_rechnung(self) -> bool:
        return self.belegart == "rechnung"


class Rechnungsposition(db.Model):
    __tablename__ = "rechnungsposition"
    __table_args__ = (
        CheckConstraint("typ IN ('artikel', 'text')", name="position_typ"),
        CheckConstraint("rabatt_bp BETWEEN 0 AND 10000", name="position_rabatt"),
        CheckConstraint("typ = 'text' OR menge_tausendstel > 0", name="position_menge"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    rechnung_id: Mapped[int] = mapped_column(ForeignKey("rechnung.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    typ: Mapped[str] = mapped_column(String(10), default="artikel")
    artikel_id: Mapped[int | None] = mapped_column(ForeignKey("artikel.id", ondelete="SET NULL"))
    bezeichnung: Mapped[str] = mapped_column(String(200), default="")
    beschreibung: Mapped[str | None] = mapped_column(Text)
    menge_tausendstel: Mapped[int] = mapped_column(BigInteger, default=1000)
    einheit: Mapped[str | None] = mapped_column(String(30))
    einzelpreis_cent: Mapped[int] = mapped_column(BigInteger, default=0)
    rabatt_bp: Mapped[int] = mapped_column(Integer, default=0)
    betrag_cent: Mapped[int] = mapped_column(BigInteger, default=0)

    rechnung: Mapped[Rechnung] = relationship(back_populates="positionen")
