"""Ausgangsbeleg: Rechnung für Verkäufe vor Ort, Kunde nur auf Wunsch

Revision ID: c8d2e4f6a179
Revises: b4e6a8c0d215
Create Date: 2026-12-21 10:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "c8d2e4f6a179"
down_revision = "b4e6a8c0d215"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "rechnung",
        sa.Column("ausgangsbeleg", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade():
    op.drop_column("rechnung", "ausgangsbeleg")
