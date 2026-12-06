"""Add optional event_key and partial unique index on notifications for idempotent retries.

Revision ID: 0004_notification_event_key
Revises: 0003_duplicate_match_factors
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_notification_event_key"
down_revision: str | Sequence[str] | None = "0003_duplicate_match_factors"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "notifications",
        sa.Column("event_key", sa.String(length=160), nullable=True),
    )
    op.create_index(
        "uq_notifications_user_event_key",
        "notifications",
        ["user_id", "event_key"],
        unique=True,
        postgresql_where=sa.text("event_key IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_notifications_user_event_key", table_name="notifications")
    op.drop_column("notifications", "event_key")
