"""Sitzungen widerrufbar: Stand je Konto

Revision ID: d1f3a5c7e902
Revises: c8d2e4f6a179
Create Date: 2026-12-27

"""

import sqlalchemy as sa
from alembic import op

revision = "d1f3a5c7e902"
down_revision = "c8d2e4f6a179"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "nutzer", sa.Column("sitzung_version", sa.Integer(), server_default="0", nullable=False)
    )


def downgrade():
    op.drop_column("nutzer", "sitzung_version")
