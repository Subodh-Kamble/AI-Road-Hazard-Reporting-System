"""Pydantic v2 schemas for admin queue, assignments, status workflow, and authority actions."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.analysis import ReportAnalysisOut
from app.schemas.duplicate import ReportDuplicatesOut
from app.schemas.priority import PriorityOut
from app.schemas.report import ReportOut, ReportStatusHistoryOut
from app.schemas.verification import VerificationSummaryOut


class AdminReporterBriefOut(BaseModel):
    """Reporter identity summary visible exclusively to administrators."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    email: str
    phone: str | None = None
    is_active: bool


class AssignmentOut(BaseModel):
    """Authority assignment record with department and optional assignee details."""

    id: uuid.UUID
    report_id: uuid.UUID
    department_id: uuid.UUID
    department_name: str
    assignee_id: uuid.UUID | None = None
    assignee_name: str | None = None
    assigned_by: uuid.UUID
    is_active: bool
    notes: str | None = None
    ended_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class AdminReportListItemOut(BaseModel):
    """Admin work-queue row pairing a report with reporter, duplicate flag, and active owner."""

    report: ReportOut
    reporter: AdminReporterBriefOut
    has_pending_duplicate: bool
    active_assignment: AssignmentOut | None = None


class AdminReportDetailOut(BaseModel):
    """Complete administrative case view of a hazard report."""

    report: ReportOut
    reporter: AdminReporterBriefOut
    analysis: ReportAnalysisOut
    duplicates: ReportDuplicatesOut
    votes: VerificationSummaryOut
    priority: PriorityOut
    assignments: list[AssignmentOut]
    history: list[ReportStatusHistoryOut]


class AuthorityReportListItemOut(BaseModel):
    """Assigned authority work-queue item (excludes reporter identity)."""

    report: ReportOut
    active_assignment: AssignmentOut


class AuthorityReportDetailOut(BaseModel):
    """Assigned authority detail view (excludes reporter identity and voter PII)."""

    report: ReportOut
    active_assignment: AssignmentOut
    analysis: ReportAnalysisOut
    priority: PriorityOut
    history: list[ReportStatusHistoryOut]


class AdminStatusTransitionRequest(BaseModel):
    """Admin status transition payload delegated to status_service.transition."""

    model_config = ConfigDict(extra="forbid")

    to_status: Literal[
        "submitted",
        "under_review",
        "verified",
        "assigned",
        "in_progress",
        "resolved",
        "rejected",
    ]
    remarks: str | None = Field(default=None, max_length=1000)

    @field_validator("remarks")
    @classmethod
    def clean_remarks(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class AdminCategoryUpdateRequest(BaseModel):
    """Admin category reassignment payload with mandatory reason."""

    model_config = ConfigDict(extra="forbid")

    category_id: int = Field(..., ge=1)
    reason: str = Field(..., min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3 or len(cleaned) > 500:
            raise ValueError("Reason must be between 3 and 500 characters.")
        return cleaned


class AssignmentCreateRequest(BaseModel):
    """Admin payload for assigning or reassigning a hazard report."""

    model_config = ConfigDict(extra="forbid")

    department_id: uuid.UUID
    assignee_id: uuid.UUID | None = None
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("notes")
    @classmethod
    def clean_notes(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class AssignmentUnassignRequest(BaseModel):
    """Admin payload for ending an active authority assignment."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(..., min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3 or len(cleaned) > 500:
            raise ValueError("Reason must be between 3 and 500 characters.")
        return cleaned


class AuthorityStartRequest(BaseModel):
    """Optional notes payload when an authority starts work on an assigned report."""

    model_config = ConfigDict(extra="forbid")

    remarks: str | None = Field(default=None, max_length=1000)

    @field_validator("remarks")
    @classmethod
    def clean_remarks(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class AuthorityResolveRequest(BaseModel):
    """Mandatory resolution notes payload when an authority marks a report resolved."""

    model_config = ConfigDict(extra="forbid")

    resolution_notes: str = Field(..., min_length=10, max_length=2000)

    @field_validator("resolution_notes")
    @classmethod
    def clean_notes(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 10 or len(cleaned) > 2000:
            raise ValueError("Resolution notes must be between 10 and 2000 characters.")
        return cleaned
