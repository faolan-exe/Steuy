"""Bekannte Geräte widerrufbar: Stand je Konto

Revision ID: e2a4c6f8b013
Revises: d1f3a5c7e902
Create Date: 2026-12-27

"""

import sqlalchemy as sa
from alembic import op

revision = "e2a4c6f8b013"
down_revision = "d1f3a5c7e902"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "nutzer", sa.Column("geraete_version", sa.Integer(), server_default="0", nullable=False)
    )


def downgrade():
    op.drop_column("nutzer", "geraete_version")
