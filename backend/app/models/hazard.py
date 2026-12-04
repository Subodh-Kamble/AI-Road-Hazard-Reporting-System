"""Hazard category, hazard report, and report image models."""

import uuid
from datetime import datetime
from decimal import Decimal

from geoalchemy2 import Geography
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, CreatedAtMixin, TimestampMixin, UUIDPrimaryKeyMixin

REPORT_STATUS_CHECK = (
    "status IN ('submitted', 'under_review', 'verified', 'assigned', "
    "'in_progress', 'resolved', 'rejected')"
)
SEVERITY_CHECK = "severity IN ('critical', 'high', 'medium', 'low')"


class HazardCategory(TimestampMixin, Base):
    """Catalog of reportable road hazard categories and baseline risk weights."""

    __tablename__ = "hazard_categories"
    __table_args__ = (
        CheckConstraint("base_risk >= 0 AND base_risk <= 1", name="base_risk_range"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    base_risk: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False)
    ai_supported: Mapped[bool] = mapped_column(
        Boolean,
        server_default=text("false"),
        nullable=False,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        server_default=text("true"),
        nullable=False,
    )

    reports: Mapped[list["HazardReport"]] = relationship(back_populates="category")


class HazardReport(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Citizen-submitted road hazard report with PostGIS geography point."""

    __tablename__ = "hazard_reports"
    __table_args__ = (
        CheckConstraint(
            "location_source IN ('gps', 'manual')",
            name="valid_location_source",
        ),
        CheckConstraint(
            "location_accuracy_m IS NULL OR location_accuracy_m >= 0",
            name="non_negative_location_accuracy",
        ),
        CheckConstraint(
            "location_risk >= 0 AND location_risk <= 1",
            name="location_risk_range",
        ),
        CheckConstraint(REPORT_STATUS_CHECK, name="valid_status"),
        CheckConstraint(
            f"severity IS NULL OR {SEVERITY_CHECK}",
            name="valid_severity",
        ),
        CheckConstraint(
            "priority_score IS NULL OR (priority_score >= 0 AND priority_score <= 100)",
            name="priority_score_range",
        ),
        CheckConstraint(
            "duplicate_of_id IS NULL OR duplicate_of_id <> id",
            name="not_duplicate_of_self",
        ),
        Index("ix_hazard_reports_location", "location", postgresql_using="gist"),
        Index("ix_hazard_reports_status", "status"),
        Index("ix_hazard_reports_severity", "severity"),
        Index("ix_hazard_reports_category_id", "category_id"),
        Index("ix_hazard_reports_user_id", "user_id"),
        Index("ix_hazard_reports_created_at", "created_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    category_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("hazard_categories.id", ondelete="RESTRICT"),
        nullable=False,
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    location: Mapped[object] = mapped_column(
        Geography(geometry_type="POINT", srid=4326, spatial_index=False),
        nullable=False,
    )
    location_source: Mapped[str] = mapped_column(String(20), nullable=False)
    location_accuracy_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    address_text: Mapped[str | None] = mapped_column(String(500), nullable=True)
    location_risk: Mapped[Decimal] = mapped_column(
        Numeric(4, 3),
        server_default=text("0.5"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(30),
        server_default=text("'submitted'"),
        nullable=False,
    )
    severity: Mapped[str | None] = mapped_column(String(20), nullable=True)
    priority_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    duplicate_of_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("hazard_reports.id", ondelete="RESTRICT"),
        nullable=True,
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    category: Mapped["HazardCategory"] = relationship(back_populates="reports")
    images: Mapped[list["ReportImage"]] = relationship(
        back_populates="report",
        cascade="all, delete-orphan",
    )


class ReportImage(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Uploaded image metadata and cryptographic/perceptual hashes for a hazard report."""

    __tablename__ = "report_images"
    __table_args__ = (
        CheckConstraint("size_bytes > 0", name="positive_size_bytes"),
        CheckConstraint("width > 0", name="positive_width"),
        CheckConstraint("height > 0", name="positive_height"),
    )

    report_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("hazard_reports.id", ondelete="CASCADE"),
        nullable=False,
    )
    storage_key: Mapped[str] = mapped_column(String(512), unique=True, nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    phash: Mapped[str | None] = mapped_column(String(64), nullable=True)

    report: Mapped["HazardReport"] = relationship(back_populates="images")
