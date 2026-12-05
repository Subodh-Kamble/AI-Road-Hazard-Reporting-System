"""Pydantic v2 schemas for hazard severity, priority breakdown, and manual overrides."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class PriorityOverrideRequest(BaseModel):
    """Admin request body for manually overriding a report's severity band."""

    model_config = ConfigDict(extra="forbid")

    severity: Literal["critical", "high", "medium", "low"]
    reason: str = Field(..., min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: str) -> str:
        """Trim whitespace and ensure a meaningful override reason is given."""
        cleaned = value.strip()
        if len(cleaned) < 3 or len(cleaned) > 500:
            raise ValueError("Reason must be between 3 and 500 characters.")
        return cleaned


class PriorityOverrideOut(BaseModel):
    """Manual severity override metadata stored in severity_records.factors."""

    severity: Literal["critical", "high", "medium", "low"]
    reason: str
    overridden_by: uuid.UUID | None = None
    overridden_at: str


class SeverityRecordHistoryOut(BaseModel):
    """Historical severity_records entry visible to administrators."""

    id: uuid.UUID
    score: Decimal
    severity: Literal["critical", "high", "medium", "low"]
    rules_version: str
    factors: dict[str, float | None]
    weights: dict[str, float]
    contributions: dict[str, float]
    rescaled: bool
    manual_override: PriorityOverrideOut | None = None
    created_at: datetime


class PriorityOut(BaseModel):
    """Explainable priority score and severity payload for a hazard report."""

    report_id: uuid.UUID
    priority_score: Decimal
    severity: Literal["critical", "high", "medium", "low"]
    computed_severity: Literal["critical", "high", "medium", "low"]
    is_overridden: bool
    override: PriorityOverrideOut | None = None
    rules_version: str
    factors: dict[str, float | None]
    weights: dict[str, float]
    contributions: dict[str, float]
    rescaled: bool
    history: list[SeverityRecordHistoryOut] | None = None
