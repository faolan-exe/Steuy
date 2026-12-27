"""Getrenntes Kundenportal: Verbindung, Unterschrift am Angebot, Zahlungsmeldungen, Anfragen

Revision ID: b7d9f1a3c526
Revises: a5c7e9b1d304
Create Date: 2026-12-27

"""

import sqlalchemy as sa
from alembic import op

revision = "b7d9f1a3c526"
down_revision = "a5c7e9b1d304"
branch_labels = None
depends_on = None


def upgrade():
    falsch = sa.text("false")
    op.add_column("gewerbe", sa.Column("portal_adresse", sa.String(300)))
    op.add_column("gewerbe", sa.Column("portal_schluessel", sa.Text()))
    for name in ("portal_aktiv", "portal_konten", "portal_anfragen"):
        op.add_column(
            "gewerbe", sa.Column(name, sa.Boolean(), server_default=falsch, nullable=False)
        )
    op.add_column(
        "gewerbe",
        sa.Column("portal_ereignis_nr", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.add_column("gewerbe", sa.Column("portal_abgleich_am", sa.DateTime(timezone=True)))
    op.add_column("gewerbe", sa.Column("portal_fehler", sa.String(300)))
    op.add_column("gewerbe", sa.Column("portal_datenschutz", sa.Text()))

    # Eine neue Spalte mit Vorgabewert ändert keine Zeile: Der Schutz der festgeschriebenen
    # Belege (Trigger rechnung_schutz) bleibt dabei an.
    op.add_column(
        "rechnung",
        sa.Column("unterschrift_verlangt", sa.Boolean(), server_default=falsch, nullable=False),
    )

    op.add_column("kundenlink", sa.Column("unterschrift_sha256", sa.String(64)))
    op.add_column("kundenlink", sa.Column("entschieden_adresse", sa.String(60)))
    op.add_column("kontakt", sa.Column("portal_konto_seit", sa.DateTime(timezone=True)))
    op.add_column(
        "kontakt",
        sa.Column("portal_konto_gesperrt", sa.Boolean(), server_default=falsch, nullable=False),
    )

    op.create_table(
        "portal_stand",
        sa.Column("art", sa.String(10), nullable=False),
        sa.Column("kennung", sa.String(60), nullable=False),
        sa.Column("pruefsumme", sa.String(64), nullable=False),
        sa.Column(
            "uebertragen_am",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("art", "kennung"),
    )
    op.create_table(
        "zahlungsmeldung",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("rechnung_id", sa.Integer(), nullable=False),
        sa.Column("datum", sa.Date(), nullable=False),
        sa.Column("betrag_cent", sa.BigInteger(), nullable=False),
        sa.Column("hinweis", sa.String(300)),
        sa.Column(
            "gemeldet_am",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("status", sa.String(12), server_default="offen", nullable=False),
        sa.Column("erledigt_am", sa.DateTime(timezone=True)),
        sa.Column("erledigt_von", sa.Integer()),
        sa.CheckConstraint(
            "status IN ('offen', 'bestaetigt', 'verworfen')", name="zahlungsmeldung_status"
        ),
        sa.ForeignKeyConstraint(["rechnung_id"], ["rechnung.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["erledigt_von"], ["nutzer.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_zahlungsmeldung_rechnung_id", "zahlungsmeldung", ["rechnung_id"])
    op.create_index(
        "zahlungsmeldung_eine_offene",
        "zahlungsmeldung",
        ["rechnung_id"],
        unique=True,
        postgresql_where=sa.text("status = 'offen'"),
    )
    op.create_table(
        "portal_code",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kontakt_id", sa.Integer(), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("gueltig_bis", sa.DateTime(timezone=True), nullable=False),
        sa.Column("versuche", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "erstellt_am",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["kontakt_id"], ["kontakt.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_portal_code_kontakt_id", "portal_code", ["kontakt_id"])
    op.create_table(
        "kundenanfrage",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kontakt_id", sa.Integer(), nullable=False),
        sa.Column("betreff", sa.String(120)),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column(
            "eingegangen_am",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("status", sa.String(10), server_default="neu", nullable=False),
        sa.Column("erledigt_am", sa.DateTime(timezone=True)),
        sa.Column("erledigt_von", sa.Integer()),
        sa.CheckConstraint("status IN ('neu', 'erledigt')", name="kundenanfrage_status"),
        sa.ForeignKeyConstraint(["kontakt_id"], ["kontakt.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["erledigt_von"], ["nutzer.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_kundenanfrage_kontakt_id", "kundenanfrage", ["kontakt_id"])


def downgrade():
    op.drop_table("portal_code")
    op.drop_table("kundenanfrage")
    op.drop_table("zahlungsmeldung")
    op.drop_table("portal_stand")
    op.drop_column("kontakt", "portal_konto_gesperrt")
    op.drop_column("kontakt", "portal_konto_seit")
    op.drop_column("kundenlink", "entschieden_adresse")
    op.drop_column("kundenlink", "unterschrift_sha256")
    op.drop_column("rechnung", "unterschrift_verlangt")
    for name in (
        "portal_datenschutz",
        "portal_fehler",
        "portal_abgleich_am",
        "portal_ereignis_nr",
        "portal_anfragen",
        "portal_konten",
        "portal_aktiv",
        "portal_schluessel",
        "portal_adresse",
    ):
        op.drop_column("gewerbe", name)
