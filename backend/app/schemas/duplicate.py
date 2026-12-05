"""Pydantic v2 schemas for duplicate candidate matches, side-by-side comparison, and review."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.schemas.report import CategoryBrief, ReportImageOut


class DuplicateFactorsOut(BaseModel):
    """Explainable factor breakdown used to compute duplicate total_score."""

    distance_m: float
    distance_score: float
    image_score: float | None = None
    min_hamming_distance: int | None = None
    category_score: float
    age_gap_days: float
    time_score: float
    exact_copy: bool
    rescaled: bool
    weights_used: dict[str, float]


class DuplicateReportSummaryOut(BaseModel):
    """Side-by-side report summary shown to admins during duplicate review."""

    id: uuid.UUID
    category: CategoryBrief
    description: str
    latitude: float
    longitude: float
    address_text: str | None = None
    status: str
    severity: str | None = None
    priority_score: Decimal | None = None
    duplicate_of_id: uuid.UUID | None = None
    images: list[ReportImageOut]
    created_at: datetime
    updated_at: datetime


class DuplicateMatchOut(BaseModel):
    """Duplicate candidate match entry with explainable score factors."""

    id: uuid.UUID
    report_id: uuid.UUID
    candidate_id: uuid.UUID
    distance_m: float
    image_score: Decimal | None = None
    total_score: Decimal
    factors: DuplicateFactorsOut
    decision: str
    reviewed_by: uuid.UUID | None = None
    reviewed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ReportDuplicatePairOut(BaseModel):
    """Side-by-side duplicate pair relative to the inspected report."""

    match: DuplicateMatchOut
    other_report: DuplicateReportSummaryOut


class ReportDuplicatesOut(BaseModel):
    """Target report plus all candidate duplicate pairs with side-by-side summaries."""

    report: DuplicateReportSummaryOut
    matches: list[ReportDuplicatePairOut]


class DuplicateDecisionRequest(BaseModel):
    """Admin review decision payload for a candidate duplicate match."""

    model_config = ConfigDict(extra="forbid")

    decision: Literal["confirmed", "dismissed"]


class DuplicateDecisionOut(BaseModel):
    """Result returned after confirming or dismissing a duplicate match."""

    match: DuplicateMatchOut
    primary_report_id: uuid.UUID | None = None
    duplicate_report_id: uuid.UUID | None = None


class DuplicateLinkDeleteOut(BaseModel):
    """Result returned when unlinking a duplicate report from its primary."""

    report_id: uuid.UUID
    previous_duplicate_of_id: uuid.UUID
    duplicate_of_id: uuid.UUID | None = None
