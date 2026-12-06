"""Pydantic v2 schemas for report timelines, admin audit logs, and authority activity."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel


class ReportTimelineEntryOut(BaseModel):
    """Chronological timeline entry tailored to the caller's role."""

    id: uuid.UUID
    from_status: str | None = None
    to_status: str
    remarks: str | None = None
    actor_role: str
    actor_department: str | None = None
    actor_name: str | None = None
    created_at: datetime


class AuditLogOut(BaseModel):
    """Sanitized administrative audit log entry."""

    id: uuid.UUID
    actor_id: uuid.UUID | None = None
    actor_name: str | None = None
    actor_email: str | None = None
    action: str
    entity_type: str
    entity_id: str
    details: dict[str, Any] | None = None
    created_at: datetime


class AuthorityActivitySummaryOut(BaseModel):
    """Aggregate workload counters for an authority user."""

    active_assignments: int
    total_assignments: int
    started_count: int
    resolved_count: int


class AuthorityActivityItemOut(BaseModel):
    """Individual audited activity item performed by an authority user."""

    id: uuid.UUID
    action: str
    entity_type: str
    entity_id: str
    details: dict[str, Any] | None = None
    created_at: datetime


class AuthorityActivityOut(BaseModel):
    """Authority workload summary and paginated activity stream."""

    authority_id: uuid.UUID
    authority_name: str
    department_id: uuid.UUID | None = None
    department_name: str | None = None
    summary: AuthorityActivitySummaryOut
    items: list[AuthorityActivityItemOut]
    total: int
    page: int
    page_size: int
