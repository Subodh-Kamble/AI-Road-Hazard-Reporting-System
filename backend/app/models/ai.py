"""AI analysis and object detection models."""

import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import CheckConstraint, Float, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, CreatedAtMixin, TimestampMixin, UUIDPrimaryKeyMixin


class AIAnalysis(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """AI image analysis execution state and verdict for a report image."""

    __tablename__ = "ai_analyses"
    __table_args__ = (
        CheckConstraint(
            "state IN ('pending', 'completed', 'failed', 'unavailable')",
            name="valid_state",
        ),
        CheckConstraint(
            "verdict IS NULL OR verdict IN ('match', 'mismatch', 'uncertain', 'unavailable')",
            name="valid_verdict",
        ),
        CheckConstraint(
            "inference_ms IS NULL OR inference_ms >= 0",
            name="non_negative_inference_ms",
        ),
    )

    image_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("report_images.id", ondelete="CASCADE"),
        nullable=False,
    )
    state: Mapped[str] = mapped_column(String(20), nullable=False)
    verdict: Mapped[str | None] = mapped_column(String(20), nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    model_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    quality_flags: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    inference_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    detections: Mapped[list["AIDetection"]] = relationship(
        back_populates="analysis",
        cascade="all, delete-orphan",
    )


class AIDetection(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Normalized bounding-box detection produced by an AI analysis."""

    __tablename__ = "ai_detections"
    __table_args__ = (
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="confidence_range"),
        CheckConstraint("x_min >= 0 AND x_min <= 1", name="x_min_range"),
        CheckConstraint("y_min >= 0 AND y_min <= 1", name="y_min_range"),
        CheckConstraint("x_max >= 0 AND x_max <= 1 AND x_max > x_min", name="x_max_valid"),
        CheckConstraint("y_max >= 0 AND y_max <= 1 AND y_max > y_min", name="y_max_valid"),
    )

    analysis_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("ai_analyses.id", ondelete="CASCADE"),
        nullable=False,
    )
    class_label: Mapped[str] = mapped_column(String(100), nullable=False)
    confidence: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    x_min: Mapped[float] = mapped_column(Float, nullable=False)
    y_min: Mapped[float] = mapped_column(Float, nullable=False)
    x_max: Mapped[float] = mapped_column(Float, nullable=False)
    y_max: Mapped[float] = mapped_column(Float, nullable=False)

    analysis: Mapped["AIAnalysis"] = relationship(back_populates="detections")
