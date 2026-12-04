"""Enable PostGIS extension.

Revision ID: 0001_enable_postgis
Revises:
Create Date: 2026-12-04
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0001_enable_postgis"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis")


def downgrade() -> None:
    # Keep PostGIS extension intact when downgrading project schema to base.
    pass
