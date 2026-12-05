"""Pydantic v2 schemas for geospatial search, map markers, and location risk updates."""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.report import ReportOut


class NearbyReportOut(ReportOut):
    """Nearby hazard report summary including geodesic distance in meters."""

    distance_m: float


class MapMarkerOut(BaseModel):
    """Lightweight map marker representation without reporter identity."""

    id: uuid.UUID
    lat: float
    lng: float
    category_code: str
    status: str
    severity: str | None = None


class MapMarkersResponse(BaseModel):
    """Bounding-box map response capped at 500 markers with truncation indicator."""

    markers: list[MapMarkerOut]
    truncated: bool


class LocationRiskUpdateRequest(BaseModel):
    """Admin payload for adjusting a hazard report's location risk weight."""

    model_config = ConfigDict(extra="forbid")

    location_risk: Decimal = Field(..., ge=Decimal("0"), le=Decimal("1"))
    reason: str = Field(..., min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: str) -> str:
        """Trim whitespace and reject blank or overly short reasons."""
        cleaned = value.strip()
        if len(cleaned) < 3 or len(cleaned) > 500:
            raise ValueError("Reason must be between 3 and 500 characters.")
        return cleaned


class LocationRiskOut(BaseModel):
    """Confirmation payload returned after updating a report's location_risk."""

    report_id: uuid.UUID
    location_risk: Decimal
    reason: str
    updated_at: datetime
