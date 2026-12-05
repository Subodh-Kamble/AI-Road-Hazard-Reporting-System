"""Add JSONB factors column to duplicate_matches for explainable scoring.

Revision ID: 0003_duplicate_match_factors
Revises: 0002_initial_schema
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_duplicate_match_factors"
down_revision: str | Sequence[str] | None = "0002_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "duplicate_matches",
        sa.Column("factors", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("duplicate_matches", "factors")
