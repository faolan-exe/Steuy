"""Kontakte: Ansprechpartner, weitere Kontaktwege, Lieferadresse, Konditionen, Bank, Tags

Revision ID: c8e1a4d7b930
Revises: b7d9f1a3c526
Create Date: 2026-12-28

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "c8e1a4d7b930"
down_revision = "b7d9f1a3c526"
branch_labels = None
depends_on = None

SPALTEN = (
    ("kundennummer_extern", sa.String(50)),
    ("gln", sa.String(13)),
    ("liefer_name", sa.String(200)),
    ("liefer_zusatz", sa.String(200)),
    ("liefer_strasse", sa.String(200)),
    ("liefer_plz", sa.String(10)),
    ("liefer_ort", sa.String(100)),
    ("liefer_land", sa.String(100)),
    ("kontoinhaber", sa.String(200)),
    ("iban", sa.String(34)),
    ("bic", sa.String(11)),
    ("rabatt_bp", sa.Integer()),
    ("zahlungsziel_tage", sa.Integer()),
    ("skonto_bp", sa.Integer()),
    ("skonto_tage", sa.Integer()),
    ("lieferbedingung", sa.String(300)),
)


def upgrade():
    falsch = sa.text("false")
    for name, typ in SPALTEN:
        op.add_column("kontakt", sa.Column(name, typ))
    op.add_column(
        "kontakt",
        sa.Column("tags", postgresql.ARRAY(sa.String(40)), server_default="{}", nullable=False),
    )
    op.create_check_constraint(
        "kontakt_konditionen",
        "kontakt",
        "(rabatt_bp IS NULL OR rabatt_bp BETWEEN 0 AND 10000) "
        "AND (zahlungsziel_tage IS NULL OR zahlungsziel_tage BETWEEN 0 AND 365) "
        "AND ((skonto_bp IS NULL) = (skonto_tage IS NULL))",
    )
    op.create_table(
        "ansprechpartner",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kontakt_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("anrede", sa.String(30)),
        sa.Column("vorname", sa.String(100)),
        sa.Column("nachname", sa.String(100)),
        sa.Column("funktion", sa.String(100)),
        sa.Column("telefon", sa.String(50)),
        sa.Column("email", sa.String(254)),
        sa.Column("auf_beleg", sa.Boolean(), server_default=falsch, nullable=False),
        sa.Column("belege_per_mail", sa.Boolean(), server_default=falsch, nullable=False),
        sa.ForeignKeyConstraint(["kontakt_id"], ["kontakt.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_ansprechpartner_kontakt_id", "ansprechpartner", ["kontakt_id"])
    op.create_table(
        "kontaktweg",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kontakt_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("art", sa.String(10), nullable=False),
        sa.Column("wert", sa.String(300), nullable=False),
        sa.Column("bezeichnung", sa.String(50)),
        sa.CheckConstraint(
            "art IN ('email', 'telefon', 'mobil', 'fax', 'web', 'social')", name="kontaktweg_art"
        ),
        sa.ForeignKeyConstraint(["kontakt_id"], ["kontakt.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_kontaktweg_kontakt_id", "kontaktweg", ["kontakt_id"])


def downgrade():
    op.drop_table("kontaktweg")
    op.drop_table("ansprechpartner")
    op.drop_constraint("kontakt_konditionen", "kontakt", type_="check")
    op.drop_column("kontakt", "tags")
    for name, _typ in reversed(SPALTEN):
        op.drop_column("kontakt", name)
