"""Skonto auf Rechnungen und beim Zahlungseingang, eigene Kategorien

Revision ID: b4e6a8c0d215
Revises: a9c1e3f5d702
Create Date: 2026-11-27 20:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "b4e6a8c0d215"
down_revision = "a9c1e3f5d702"
branch_labels = None
depends_on = None


def upgrade():
    # Vereinbartes Skonto: Prozent in Basispunkten (200 = 2 %) und Frist in Tagen ab Rechnungsdatum
    op.add_column(
        "rechnung", sa.Column("skonto_bp", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column("rechnung", sa.Column("skonto_tage", sa.Integer(), nullable=True))
    op.create_check_constraint(
        "rechnung_skonto",
        "rechnung",
        "(skonto_bp = 0 AND skonto_tage IS NULL) "
        "OR (skonto_bp BETWEEN 1 AND 9999 AND skonto_tage BETWEEN 1 AND 365)",
    )

    # Abgezogenes Skonto: mindert den offenen Betrag, ist aber kein Geldeingang (zählt nicht
    # in der EÜR). Gehört immer zu einer Zahlung und wird mit ihr rückgängig gemacht.
    op.create_table(
        "skonto",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("rechnung_id", sa.Integer(), nullable=False),
        sa.Column("zahlung_id", sa.Integer(), nullable=False),
        sa.Column("datum", sa.Date(), nullable=False),
        sa.Column("betrag_cent", sa.BigInteger(), nullable=False),
        sa.Column("storno_von_id", sa.Integer(), nullable=True),
        sa.Column("erfasst_von", sa.Integer(), nullable=False),
        sa.Column(
            "erfasst_am",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(storno_von_id IS NULL AND betrag_cent > 0) "
            "OR (storno_von_id IS NOT NULL AND betrag_cent < 0)",
            name="skonto_vorzeichen",
        ),
        sa.ForeignKeyConstraint(["erfasst_von"], ["nutzer.id"]),
        sa.ForeignKeyConstraint(["rechnung_id"], ["rechnung.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["zahlung_id"], ["zahlung.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["storno_von_id"], ["skonto.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("storno_von_id"),
    )
    op.create_index(
        "skonto_einmal_je_zahlung",
        "skonto",
        ["zahlung_id"],
        unique=True,
        postgresql_where=sa.text("storno_von_id IS NULL"),
    )
    op.execute(
        """
        CREATE FUNCTION skonto_schuetzen() RETURNS trigger AS $$
        BEGIN
            IF TG_OP IN ('UPDATE', 'DELETE') THEN
                RAISE EXCEPTION 'Skonto ist unveränderlich, Korrektur nur per Gegenbuchung';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE TRIGGER skonto_schutz BEFORE UPDATE OR DELETE ON skonto "
        "FOR EACH ROW EXECUTE FUNCTION skonto_schuetzen()"
    )

    # Eigene Kategorien zählen in der Anlage EÜR (und im DATEV-Export) wie ihr Vorbild
    op.add_column("kategorie", sa.Column("vorbild_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "kategorie_vorbild", "kategorie", "kategorie", ["vorbild_id"], ["id"], ondelete="RESTRICT"
    )
    op.create_check_constraint(
        "kategorie_vorbild_nicht_selbst", "kategorie", "vorbild_id IS NULL OR vorbild_id <> id"
    )


def downgrade():
    op.drop_constraint("kategorie_vorbild_nicht_selbst", "kategorie", type_="check")
    op.drop_constraint("kategorie_vorbild", "kategorie", type_="foreignkey")
    op.drop_column("kategorie", "vorbild_id")
    op.execute("DROP TRIGGER skonto_schutz ON skonto")
    op.execute("DROP FUNCTION skonto_schuetzen()")
    op.drop_index("skonto_einmal_je_zahlung", table_name="skonto")
    op.drop_table("skonto")
    op.drop_constraint("rechnung_skonto", "rechnung", type_="check")
    op.drop_column("rechnung", "skonto_tage")
    op.drop_column("rechnung", "skonto_bp")
