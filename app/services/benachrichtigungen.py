"""Postfach auf dem Dashboard: was Kunden getan haben, während niemand hingesehen hat.

Die Meldungen entstehen zusätzlich zur Mail an den Inhaber und auch dann, wenn kein Mailversand
eingerichtet ist. Gelesen gilt je Person.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, delete, func, select
from sqlalchemy.dialects.postgresql import insert

from app.extensions import db
from app.models import Benachrichtigung, BenachrichtigungGelesen, Nutzer

# Art → (Symbol, Farbe, worauf objekt_id zeigt)
ARTEN = {
    "angebot_angenommen": ("haken", "gruen", "rechnung"),
    "angebot_abgelehnt": ("zu", "rot", "rechnung"),
    "zahlung_gemeldet": ("bank", "blau", "rechnung"),
    "anfrage": ("chat", "blau", "anfrage"),
    "konto_angelegt": ("nutzer", "blau", "kontakt"),
    "konto_geloescht": ("nutzer", "grau", "kontakt"),
    "link_gesperrt": ("zu", "orange", "rechnung"),
    "portal_angehalten": ("einstellungen", "rot", "portal"),
}
AUFBEWAHRUNG = timedelta(days=365)
# Wer neu dazukommt, soll nicht alles Alte abarbeiten: Davon ist nur der letzte Monat „neu“
RUECKBLICK = timedelta(days=30)


@dataclass(frozen=True)
class Eintrag:
    meldung: Benachrichtigung
    neu: bool

    @property
    def symbol(self) -> str:
        return ARTEN.get(self.meldung.art, ("glocke",))[0]

    @property
    def farbe(self) -> str:
        return ARTEN.get(self.meldung.art, ("", "grau"))[1]


def melde(
    art: str,
    titel: str,
    *,
    kunde: str | None = None,
    nachricht: str | None = None,
    objekt_id: int | None = None,
) -> None:
    """Legt eine Benachrichtigung an. Ohne Commit: Sie gilt genau dann, wenn auch der Vorgang
    gilt, zu dem sie gehört."""
    if art not in ARTEN:
        raise ValueError(f"unbekannte Art: {art}")
    db.session.execute(
        delete(Benachrichtigung).where(
            Benachrichtigung.erstellt_am < datetime.now(UTC) - AUFBEWAHRUNG
        )
    )
    db.session.add(
        Benachrichtigung(
            art=art,
            titel=titel[:200],
            kunde=(kunde or "")[:200] or None,
            nachricht=" ".join((nachricht or "").split())[:300] or None,
            objekt_id=objekt_id,
        )
    )


def _gelesen_von(nutzer: Nutzer):
    return and_(
        BenachrichtigungGelesen.benachrichtigung_id == Benachrichtigung.id,
        BenachrichtigungGelesen.nutzer_id == nutzer.id,
    )


def _neu(nutzer: Nutzer):
    return and_(
        ~select(BenachrichtigungGelesen.nutzer_id).where(_gelesen_von(nutzer)).exists(),
        Benachrichtigung.erstellt_am >= nutzer.erstellt_am - RUECKBLICK,
    )


def anzahl_neu(nutzer: Nutzer) -> int:
    return db.session.scalar(select(func.count()).select_from(Benachrichtigung).where(_neu(nutzer)))


def liste(nutzer: Nutzer, nur_neue: bool, anzahl: int, ueberspringen: int = 0) -> list[Eintrag]:
    abfrage = select(Benachrichtigung, _neu(nutzer)).order_by(
        Benachrichtigung.erstellt_am.desc(), Benachrichtigung.id.desc()
    )
    if nur_neue:
        abfrage = abfrage.where(_neu(nutzer))
    zeilen = db.session.execute(abfrage.limit(anzahl).offset(ueberspringen))
    return [Eintrag(meldung, neu) for meldung, neu in zeilen]


def markiere_gelesen(nutzer: Nutzer, meldung_id: int) -> None:
    db.session.execute(
        insert(BenachrichtigungGelesen)
        .values(benachrichtigung_id=meldung_id, nutzer_id=nutzer.id)
        .on_conflict_do_nothing()
    )
    db.session.commit()


def markiere_ungelesen(nutzer: Nutzer, meldung_id: int) -> None:
    db.session.execute(
        delete(BenachrichtigungGelesen).where(
            BenachrichtigungGelesen.benachrichtigung_id == meldung_id,
            BenachrichtigungGelesen.nutzer_id == nutzer.id,
        )
    )
    db.session.commit()


def markiere_alle_gelesen(nutzer: Nutzer, bis_id: int) -> None:
    """Alles bis zur neuesten angezeigten Meldung. Was seitdem dazukam, bleibt neu."""
    offene = select(Benachrichtigung.id, db.literal(nutzer.id)).where(
        _neu(nutzer), Benachrichtigung.id <= bis_id
    )
    db.session.execute(
        insert(BenachrichtigungGelesen)
        .from_select(["benachrichtigung_id", "nutzer_id"], offene)
        .on_conflict_do_nothing()
    )
    db.session.commit()


def neueste_id() -> int:
    return db.session.scalar(select(func.max(Benachrichtigung.id))) or 0


def postfach(nutzer: Nutzer, nur_neue: bool, anzahl: int, ueberspringen: int = 0) -> dict:
    """Alles, was eine Ansicht des Postfachs braucht."""
    bis_id = neueste_id()
    eintraege = liste(nutzer, nur_neue, anzahl + 1, ueberspringen)
    return {
        "eintraege": eintraege[:anzahl],
        "weitere": len(eintraege) > anzahl,
        "neu": anzahl_neu(nutzer),
        "bis_id": bis_id,
    }
