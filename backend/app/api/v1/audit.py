"""Read-only report timeline, admin audit-log, and authority activity endpoints."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.v1.deps import get_current_user, require_roles
from app.database.session import get_db
from app.models.auth import User
from app.schemas.audit import AuditLogOut, AuthorityActivityOut, ReportTimelineEntryOut
from app.schemas.common import PaginatedResponse
from app.services.audit_view_service import (
    get_authority_activity,
    get_report_timeline,
    list_audit_logs,
)

timeline_router = APIRouter(prefix="/reports", tags=["audit"])
admin_audit_router = APIRouter(prefix="/admin", tags=["audit"])
authority_activity_router = APIRouter(prefix="/authority", tags=["audit"])


@timeline_router.get(
    "/{report_id}/timeline",
    response_model=list[ReportTimelineEntryOut],
    summary="Get role-filtered status timeline for a hazard report",
)
def read_report_timeline(
    report_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[ReportTimelineEntryOut]:
    """Return chronological report timeline (citizens see role/dept; admin sees names)."""
    return get_report_timeline(db, report_id=report_id, viewer=current_user)


@admin_audit_router.get(
    "/audit-logs",
    response_model=PaginatedResponse[AuditLogOut],
    summary="Filter and paginate security & operational audit logs (admin only)",
)
def read_audit_logs(
    actor: uuid.UUID | None = Query(default=None),
    action: str | None = Query(default=None),
    entity: str | None = Query(default=None),
    entity_type: str | None = Query(default=None),
    entity_id: str | None = Query(default=None),
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> PaginatedResponse[AuditLogOut]:
    """Return paginated sanitized audit logs for administrators."""
    return list_audit_logs(
        db,
        actor_id=actor,
        action=action,
        entity=entity,
        entity_type=entity_type,
        entity_id=entity_id,
        date_from=date_from,
        date_to=date_to,
        page=page,
        page_size=page_size,
    )


@admin_audit_router.get(
    "/authorities/{user_id}/activity",
    response_model=AuthorityActivityOut,
    summary="Inspect assignment summary and activity history for an authority user (admin only)",
)
def read_admin_authority_activity(
    user_id: uuid.UUID,
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> AuthorityActivityOut:
    """Inspect workload metrics and audit history for a specific authority user."""
    return get_authority_activity(
        db,
        authority_user_id=user_id,
        date_from=date_from,
        date_to=date_to,
        page=page,
        page_size=page_size,
    )


@authority_activity_router.get(
    "/activity",
    response_model=AuthorityActivityOut,
    summary="Get own assignment summary and activity history (authority only)",
)
def read_own_authority_activity(
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    authority: User = Depends(require_roles("authority")),
    db: Session = Depends(get_db),
) -> AuthorityActivityOut:
    """Return workload metrics and audit history for the signed-in authority user."""
    return get_authority_activity(
        db,
        authority_user_id=authority.id,
        date_from=date_from,
        date_to=date_to,
        page=page,
        page_size=page_size,
    )
