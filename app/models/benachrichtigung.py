from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.extensions import db


class Benachrichtigung(db.Model):
    """Etwas ist ohne eigenes Zutun passiert, z. B. hat ein Kunde ein Angebot angenommen."""

    __tablename__ = "benachrichtigung"

    id: Mapped[int] = mapped_column(primary_key=True)
    art: Mapped[str] = mapped_column(String(30))
    titel: Mapped[str] = mapped_column(String(200))
    kunde: Mapped[str | None] = mapped_column(String(200))
    # Vom Kunden frei eingetippt, wird nur als Zitat gezeigt
    nachricht: Mapped[str | None] = mapped_column(String(300))
    # Rechnung, Angebot, Kontakt oder Anfrage, je nach Art (services/benachrichtigungen.py)
    objekt_id: Mapped[int | None] = mapped_column(Integer)
    erstellt_am: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )


class BenachrichtigungGelesen(db.Model):
    """Gelesen gilt je Person: Klickt eine sie weg, sehen die anderen sie weiter."""

    __tablename__ = "benachrichtigung_gelesen"

    benachrichtigung_id: Mapped[int] = mapped_column(
        ForeignKey("benachrichtigung.id", ondelete="CASCADE"), primary_key=True
    )
    nutzer_id: Mapped[int] = mapped_column(
        ForeignKey("nutzer.id", ondelete="CASCADE"), primary_key=True
    )
    gelesen_am: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
