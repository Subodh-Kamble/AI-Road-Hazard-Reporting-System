"""Duplicate detection, community verification, and severity scoring models."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, CreatedAtMixin, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.hazard import SEVERITY_CHECK


class DuplicateMatch(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Candidate duplicate pair between two hazard reports."""

    __tablename__ = "duplicate_matches"
    __table_args__ = (
        UniqueConstraint("report_id", "candidate_id"),
        CheckConstraint("report_id <> candidate_id", name="not_self_candidate"),
        CheckConstraint(
            "image_score IS NULL OR (image_score >= 0 AND image_score <= 1)",
            name="image_score_range",
        ),
        CheckConstraint("distance_m >= 0", name="non_negative_distance"),
        CheckConstraint("total_score >= 0 AND total_score <= 1", name="total_score_range"),
        CheckConstraint(
            "decision IN ('pending', 'confirmed', 'dismissed')",
            name="valid_decision",
        ),
    )

    report_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("hazard_reports.id", ondelete="RESTRICT"),
        nullable=False,
    )
    candidate_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("hazard_reports.id", ondelete="RESTRICT"),
        nullable=False,
    )
    image_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 4), nullable=True)
    distance_m: Mapped[float] = mapped_column(Float, nullable=False)
    total_score: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    factors: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    decision: Mapped[str] = mapped_column(
        String(20),
        server_default=text("'pending'"),
        nullable=False,
    )
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CommunityVerification(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Citizen vote confirming or disputing an existing hazard report."""

    __tablename__ = "community_verifications"
    __table_args__ = (
        UniqueConstraint("report_id", "user_id"),
        CheckConstraint("vote IN ('confirm', 'dispute')", name="valid_vote"),
        CheckConstraint("distance_m >= 0", name="non_negative_distance"),
    )

    report_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("hazard_reports.id", ondelete="RESTRICT"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    vote: Mapped[str] = mapped_column(String(20), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    distance_m: Mapped[float] = mapped_column(Float, nullable=False)


class SeverityRecord(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Recorded priority and severity evaluation snapshot for a hazard report."""

    __tablename__ = "severity_records"
    __table_args__ = (
        CheckConstraint("score >= 0 AND score <= 100", name="score_range"),
        CheckConstraint(SEVERITY_CHECK, name="valid_severity"),
    )

    report_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("hazard_reports.id", ondelete="RESTRICT"),
        nullable=False,
    )
    score: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False)
    factors: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    rules_version: Mapped[str] = mapped_column(String(32), nullable=False)
