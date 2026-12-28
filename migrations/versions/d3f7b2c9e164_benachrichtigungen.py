"""Benachrichtigungen: Postfach auf dem Dashboard

Revision ID: d3f7b2c9e164
Revises: c8e1a4d7b930
Create Date: 2026-12-28

"""

import sqlalchemy as sa
from alembic import op

revision = "d3f7b2c9e164"
down_revision = "c8e1a4d7b930"
branch_labels = None
depends_on = None


def upgrade():
    jetzt = sa.func.now()
    op.create_table(
        "benachrichtigung",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("art", sa.String(30), nullable=False),
        sa.Column("titel", sa.String(200), nullable=False),
        sa.Column("kunde", sa.String(200)),
        sa.Column("nachricht", sa.String(300)),
        sa.Column("objekt_id", sa.Integer()),
        sa.Column(
            "erstellt_am", sa.DateTime(timezone=True), server_default=jetzt, nullable=False
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_benachrichtigung_erstellt_am", "benachrichtigung", ["erstellt_am"])
    op.create_table(
        "benachrichtigung_gelesen",
        sa.Column("benachrichtigung_id", sa.Integer(), nullable=False),
        sa.Column("nutzer_id", sa.Integer(), nullable=False),
        sa.Column("gelesen_am", sa.DateTime(timezone=True), server_default=jetzt, nullable=False),
        sa.ForeignKeyConstraint(
            ["benachrichtigung_id"], ["benachrichtigung.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["nutzer_id"], ["nutzer.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("benachrichtigung_id", "nutzer_id"),
    )
    # Was Kunden in den letzten 30 Tagen online entschieden haben, steht gleich im Postfach
    op.execute(
        """
        INSERT INTO benachrichtigung (art, titel, kunde, nachricht, objekt_id, erstellt_am)
        SELECT 'angebot_' || r.status,
               'Angebot ' || coalesce(r.nummer, '') || ' ' || r.status,
               left(r.empfaenger_name, 200), left(l.kommentar, 300), r.id, l.entschieden_am
        FROM kundenlink l JOIN rechnung r ON r.id = l.rechnung_id
        WHERE r.belegart = 'angebot' AND r.status IN ('angenommen', 'abgelehnt')
          AND l.entschieden_am > now() - interval '30 days'
        ORDER BY l.entschieden_am
        """
    )


def downgrade():
    op.drop_table("benachrichtigung_gelesen")
    op.drop_table("benachrichtigung")
