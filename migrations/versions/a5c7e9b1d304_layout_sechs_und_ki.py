"""Drucklayout: sechstes Layout und Logo links mit Schrift rechts. KI: Schlüssel und Schalter

Revision ID: a5c7e9b1d304
Revises: e2a4c6f8b013
Create Date: 2026-12-27

"""

import sqlalchemy as sa
from alembic import op

revision = "a5c7e9b1d304"
down_revision = "e2a4c6f8b013"
branch_labels = None
depends_on = None


def _grenzen(layouts: int, positionen: str) -> None:
    op.drop_constraint("drucklayout_layout", "drucklayout", type_="check")
    op.create_check_constraint(
        "drucklayout_layout", "drucklayout", f"layout BETWEEN 1 AND {layouts}"
    )
    op.drop_constraint("drucklayout_logo_position", "drucklayout", type_="check")
    op.create_check_constraint(
        "drucklayout_logo_position", "drucklayout", f"logo_position IN ({positionen})"
    )


def upgrade():
    _grenzen(6, "'auto', 'links', 'mitte', 'rechts', 'geteilt'")
    op.add_column("gewerbe", sa.Column("ki_schluessel", sa.Text(), nullable=True))
    op.add_column(
        "gewerbe",
        sa.Column("ki_modell", sa.String(60), server_default="claude-opus-5-6", nullable=False),
    )
    op.add_column(
        "gewerbe", sa.Column("ki_belege", sa.Boolean(), server_default=sa.true(), nullable=False)
    )
    op.add_column(
        "gewerbe", sa.Column("ki_chat", sa.Boolean(), server_default=sa.true(), nullable=False)
    )
    op.add_column("beleg", sa.Column("ki_status", sa.String(10), nullable=True))
    op.add_column("beleg", sa.Column("ki_seit", sa.DateTime(timezone=True), nullable=True))
    op.add_column("beleg", sa.Column("ki_fehler", sa.Text(), nullable=True))
    op.create_check_constraint(
        "beleg_ki_status", "beleg", "ki_status IN ('wartet', 'laeuft', 'fertig', 'fehler')"
    )


def downgrade():
    op.drop_constraint("beleg_ki_status", "beleg", type_="check")
    for spalte in ("ki_fehler", "ki_seit", "ki_status"):
        op.drop_column("beleg", spalte)
    for spalte in ("ki_chat", "ki_belege", "ki_modell", "ki_schluessel"):
        op.drop_column("gewerbe", spalte)
    # Das sechste Layout und den neuen Platz gibt es vorher nicht: auf die nächsten Verwandten
    op.execute("UPDATE drucklayout SET layout = 2 WHERE layout = 6")
    op.execute("UPDATE drucklayout SET logo_position = 'links' WHERE logo_position = 'geteilt'")
    _grenzen(5, "'auto', 'links', 'mitte', 'rechts'")
