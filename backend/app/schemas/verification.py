"""Pydantic v2 schemas for community verification votes and verification summaries."""

import math
import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class VerificationCreateRequest(BaseModel):
    """Citizen vote submission payload (exact voter coordinates are never persisted)."""

    model_config = ConfigDict(extra="forbid")

    vote: Literal["confirm", "dispute"]
    comment: str | None = Field(default=None, max_length=500)
    latitude: float = Field(..., ge=-90.0, le=90.0)
    longitude: float = Field(..., ge=-180.0, le=180.0)

    @field_validator("comment")
    @classmethod
    def clean_comment(cls, value: str | None) -> str | None:
        """Trim optional comment and collapse blank strings to None."""
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) > 500:
            raise ValueError("Comment must not exceed 500 characters.")
        return cleaned or None

    @field_validator("latitude", "longitude")
    @classmethod
    def ensure_finite(cls, value: float) -> float:
        """Reject NaN/inf coordinate values."""
        if not math.isfinite(value):
            raise ValueError("Coordinate must be a finite number.")
        return float(value)


class VerificationRecordOut(BaseModel):
    """Individual verification vote record exposed exclusively to administrators."""

    id: uuid.UUID
    user_id: uuid.UUID
    voter_name: str
    vote: Literal["confirm", "dispute"]
    comment: str | None = None
    distance_m: float
    created_at: datetime


class VerificationSummaryOut(BaseModel):
    """Community verification summary for a hazard report."""

    report_id: uuid.UUID
    confirms: int
    disputes: int
    total_votes: int
    confidence: float
    my_vote: Literal["confirm", "dispute"] | None = None
    records: list[VerificationRecordOut] | None = None
