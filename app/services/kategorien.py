"""Eigene Kategorien für Einnahmen und Ausgaben (docs/domain/euer.md).

Eine eigene Kategorie braucht ein Vorbild aus den mitgelieferten Kategorien. In der Anlage EÜR,
im DATEV-Export und bei der Nachfrage zur Abschreibung zählt sie wie dieses Vorbild. So muss
steuy keine Zeile des Vordrucks raten, und wenn sich die Zeilen im nächsten Jahr verschieben,
wandert die eigene Kategorie mit.
"""

from sqlalchemy import func, select

from app.extensions import db
from app.models import Buchung, Kategorie
from app.services.protokoll import protokolliere

NAME_MAX = 80


class KategorieUngueltig(ValueError):
    def __init__(self, text: str, feld: str = "name"):
        super().__init__(text)
        self.feld = feld


def mitgelieferte(art: str | None = None) -> list[Kategorie]:
    """Die Kategorien, die als Vorbild taugen (mitgeliefert und aktiv)."""
    abfrage = (
        select(Kategorie)
        .where(Kategorie.vorbild_id.is_(None), Kategorie.aktiv)
        .order_by(Kategorie.art.desc(), Kategorie.sortierung, Kategorie.id)
    )
    if art:
        abfrage = abfrage.where(Kategorie.art == art)
    return list(db.session.execute(abfrage).scalars())


def eigene() -> list[Kategorie]:
    return list(
        db.session.execute(
            select(Kategorie)
            .where(Kategorie.vorbild_id.is_not(None))
            .order_by(Kategorie.art.desc(), Kategorie.name)
        ).scalars()
    )


def anzahl_buchungen(kategorie: Kategorie) -> int:
    return db.session.execute(
        select(func.count()).select_from(Buchung).where(Buchung.kategorie_id == kategorie.id)
    ).scalar_one()


def _pruefe_name(name: str, ausser: Kategorie | None = None) -> str:
    name = " ".join((name or "").split())
    if not name:
        raise KategorieUngueltig("Bitte einen Namen angeben.")
    if len(name) > NAME_MAX:
        raise KategorieUngueltig(f"Der Name darf höchstens {NAME_MAX} Zeichen lang sein.")
    abfrage = select(Kategorie).where(func.lower(Kategorie.name) == name.lower())
    if ausser is not None:
        abfrage = abfrage.where(Kategorie.id != ausser.id)
    if db.session.execute(abfrage).first():
        raise KategorieUngueltig(f"Eine Kategorie „{name}“ gibt es schon.")
    return name


def _vorbild(vorbild_id: int | None) -> Kategorie:
    vorbild = db.session.get(Kategorie, vorbild_id) if vorbild_id else None
    if vorbild is None or vorbild.vorbild_id is not None or not vorbild.aktiv:
        raise KategorieUngueltig(
            "Bitte wählen, wie die Kategorie in der EÜR zählt.", feld="vorbild_id"
        )
    return vorbild


def lege_an(
    name: str, vorbild_id: int | None, beschreibung: str | None, nutzer_id: int
) -> Kategorie:
    name = _pruefe_name(name)
    vorbild = _vorbild(vorbild_id)
    kategorie = Kategorie(
        name=name,
        art=vorbild.art,
        vorbild_id=vorbild.id,
        beschreibung=(beschreibung or "").strip() or None,
        # Im Auswahlmenü direkt hinter dem Vorbild
        sortierung=vorbild.sortierung,
    )
    db.session.add(kategorie)
    db.session.flush()
    protokolliere(
        "kategorie_angelegt",
        nutzer_id=nutzer_id,
        objekt_typ="kategorie",
        objekt_id=kategorie.id,
        details={"name": name, "vorbild": vorbild.name},
    )
    db.session.commit()
    return kategorie


def aendere(
    kategorie: Kategorie,
    name: str,
    vorbild_id: int | None,
    beschreibung: str | None,
    nutzer_id: int,
) -> bool:
    """Name und Beschreibung lassen sich immer ändern. Das Vorbild nur, solange keine Buchung
    die Kategorie nutzt, sonst änderte sich nachträglich die EÜR bereits gebuchter Jahre."""
    if not kategorie.ist_eigene:
        raise KategorieUngueltig("Mitgelieferte Kategorien lassen sich nicht ändern.")
    name = _pruefe_name(name, ausser=kategorie)
    vorbild = _vorbild(vorbild_id)
    if vorbild.id != kategorie.vorbild_id:
        if anzahl_buchungen(kategorie):
            raise KategorieUngueltig(
                "Diese Kategorie ist schon gebucht. Damit die EÜR bereits gebuchter Jahre "
                "gleich bleibt, lässt sich nicht mehr ändern, wie sie zählt. Leg dafür eine "
                "neue Kategorie an und blende diese aus.",
                feld="vorbild_id",
            )
        if vorbild.art != kategorie.art:
            raise KategorieUngueltig(
                "Aus einer Ausgabe-Kategorie wird keine Einnahme-Kategorie. Bitte eine neue "
                "anlegen.",
                feld="vorbild_id",
            )
    beschreibung = (beschreibung or "").strip() or None
    vorher = {
        "name": kategorie.name,
        "vorbild": kategorie.vorbild.name,
        "beschreibung": kategorie.beschreibung,
    }
    nachher = {"name": name, "vorbild": vorbild.name, "beschreibung": beschreibung}
    if vorher == nachher:
        return False
    kategorie.name = name
    kategorie.vorbild_id = vorbild.id
    kategorie.sortierung = vorbild.sortierung
    kategorie.beschreibung = beschreibung
    protokolliere(
        "kategorie_geaendert",
        nutzer_id=nutzer_id,
        objekt_typ="kategorie",
        objekt_id=kategorie.id,
        details={k: [vorher[k], nachher[k]] for k in vorher if vorher[k] != nachher[k]},
    )
    db.session.commit()
    return True


def setze_aktiv(kategorie: Kategorie, aktiv: bool, nutzer_id: int) -> None:
    """Ausblenden statt löschen: Gebuchte Ausgaben behalten ihre Kategorie."""
    if not kategorie.ist_eigene:
        raise KategorieUngueltig("Mitgelieferte Kategorien lassen sich nicht ausblenden.")
    if kategorie.aktiv == aktiv:
        return
    kategorie.aktiv = aktiv
    protokolliere(
        "kategorie_eingeblendet" if aktiv else "kategorie_ausgeblendet",
        nutzer_id=nutzer_id,
        objekt_typ="kategorie",
        objekt_id=kategorie.id,
        details={"name": kategorie.name},
    )
    db.session.commit()


def loesche(kategorie: Kategorie, nutzer_id: int) -> None:
    """Nur eigene Kategorien, die noch nie gebucht wurden. Sonst bleibt nur das Ausblenden."""
    if not kategorie.ist_eigene:
        raise KategorieUngueltig("Mitgelieferte Kategorien lassen sich nicht löschen.")
    if anzahl_buchungen(kategorie):
        raise KategorieUngueltig(
            "Diese Kategorie ist schon gebucht und lässt sich nur noch ausblenden."
        )
    protokolliere(
        "kategorie_geloescht",
        nutzer_id=nutzer_id,
        objekt_typ="kategorie",
        objekt_id=kategorie.id,
        details={"name": kategorie.name},
    )
    db.session.delete(kategorie)
    db.session.commit()
