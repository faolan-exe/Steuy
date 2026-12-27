"""Kundenportal (getrennter Dienst): was übertragen ist und was Kunden dort gemeldet haben."""

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db


class PortalStand(db.Model):
    """Was steuy zuletzt ins Portal geschoben hat. Die Prüfsumme sagt, ob sich etwas geändert
    hat und neu übertragen werden muss."""

    __tablename__ = "portal_stand"

    art: Mapped[str] = mapped_column(String(10), primary_key=True)  # firma, kunde, beleg, …
    kennung: Mapped[str] = mapped_column(String(60), primary_key=True)
    pruefsumme: Mapped[str] = mapped_column(String(64))
    uebertragen_am: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Zahlungsmeldung(db.Model):
    """Ein Kunde meldet im Portal, dass er bezahlt hat. Das ist nur ein Hinweis: Gebucht wird
    erst, wenn der Eingang in steuy bestätigt und die Zahlung erfasst ist."""

    __tablename__ = "zahlungsmeldung"
    __table_args__ = (
        CheckConstraint(
            "status IN ('offen', 'bestaetigt', 'verworfen')", name="zahlungsmeldung_status"
        ),
        # Je Rechnung wartet höchstens eine Meldung, auch wenn zwei Abgleiche zugleich laufen
        Index(
            "zahlungsmeldung_eine_offene",
            "rechnung_id",
            unique=True,
            postgresql_where=text("status = 'offen'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    rechnung_id: Mapped[int] = mapped_column(
        ForeignKey("rechnung.id", ondelete="CASCADE"), index=True
    )
    datum: Mapped[date] = mapped_column(Date)
    betrag_cent: Mapped[int] = mapped_column(BigInteger)
    hinweis: Mapped[str | None] = mapped_column(String(300))
    gemeldet_am: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    status: Mapped[str] = mapped_column(String(12), server_default="offen", default="offen")
    erledigt_am: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    erledigt_von: Mapped[int | None] = mapped_column(ForeignKey("nutzer.id"))

    rechnung: Mapped["Rechnung"] = relationship()  # noqa: F821


class PortalCode(db.Model):
    """Code, mit dem ein Kunde sein Kundenkonto anlegt. steuy erzeugt ihn, verschickt ihn per
    Mail und prüft die Eingabe selbst: Das Portal kennt den Code nie, es reicht nur weiter, was
    der Kunde eintippt. So kann auch ein übernommenes Portal kein Konto vortäuschen. Gespeichert
    ist nur die Prüfsumme."""

    __tablename__ = "portal_code"

    id: Mapped[int] = mapped_column(primary_key=True)
    kontakt_id: Mapped[int] = mapped_column(
        ForeignKey("kontakt.id", ondelete="CASCADE"), index=True
    )
    code_hash: Mapped[str] = mapped_column(String(64))
    gueltig_bis: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    versuche: Mapped[int] = mapped_column(Integer, server_default="0", default=0)
    erstellt_am: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Kundenanfrage(db.Model):
    """Ein Kunde mit Konto fragt im Portal ein Angebot an."""

    __tablename__ = "kundenanfrage"
    __table_args__ = (
        CheckConstraint("status IN ('neu', 'erledigt')", name="kundenanfrage_status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    kontakt_id: Mapped[int] = mapped_column(
        ForeignKey("kontakt.id", ondelete="CASCADE"), index=True
    )
    betreff: Mapped[str | None] = mapped_column(String(120))
    text: Mapped[str] = mapped_column(Text)
    eingegangen_am: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    status: Mapped[str] = mapped_column(String(10), server_default="neu", default="neu")
    erledigt_am: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    erledigt_von: Mapped[int | None] = mapped_column(ForeignKey("nutzer.id"))

    kontakt: Mapped["Kontakt"] = relationship()  # noqa: F821
