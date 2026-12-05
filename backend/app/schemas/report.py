"""Pydantic v2 schemas for hazard reports, report images, and status history."""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CategoryBrief(BaseModel):
    """Minimal hazard category metadata embedded in report responses."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str


class ReportImageOut(BaseModel):
    """Authorized image reference returned inside a hazard report."""

    id: uuid.UUID
    url: str
    width: int
    height: int


class ReportOut(BaseModel):
    """Hazard report representation without exposing reporter identity to other citizens."""

    id: uuid.UUID
    category: CategoryBrief
    description: str
    latitude: float
    longitude: float
    location_source: str
    address_text: str | None = None
    status: str
    severity: str | None = None
    priority_score: Decimal | None = None
    duplicate_of_id: uuid.UUID | None = None
    primary_status: str | None = None
    images: list[ReportImageOut]
    created_at: datetime
    updated_at: datetime
    is_mine: bool


class ReportUpdateRequest(BaseModel):
    """Owner-only update payload allowed while report status is 'submitted'."""

    model_config = ConfigDict(extra="forbid")

    description: str | None = Field(default=None, min_length=10, max_length=2000)
    category_id: int | None = Field(default=None, ge=1)
    address_text: str | None = Field(default=None, max_length=500)

    @field_validator("description")
    @classmethod
    def clean_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) < 10 or len(cleaned) > 2000:
            raise ValueError("Description must be between 10 and 2000 characters.")
        return cleaned

    @field_validator("address_text")
    @classmethod
    def clean_address_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class ReportStatusHistoryOut(BaseModel):
    """Chronological status transition entry for a hazard report."""

    id: uuid.UUID
    from_status: str | None = None
    to_status: str
    changed_by: uuid.UUID | None = None
    remarks: str | None = None
    created_at: datetime
