"""Authority assigned work-queue, inspection, start, and resolution endpoints."""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.v1.deps import require_roles
from app.core.config import Settings, get_settings
from app.database.session import get_db
from app.models.auth import User
from app.schemas.assignment import (
    AuthorityReportDetailOut,
    AuthorityReportListItemOut,
    AuthorityResolveRequest,
    AuthorityStartRequest,
)
from app.schemas.common import PaginatedResponse
from app.schemas.report import ReportOut
from app.services.assignment_service import (
    get_authority_report_detail,
    list_authority_reports,
    resolve_assigned_report,
    start_assigned_report,
)

router = APIRouter(prefix="/authority", tags=["authority"])


@router.get(
    "/reports",
    response_model=PaginatedResponse[AuthorityReportListItemOut],
    summary="List hazard reports assigned to the signed-in authority or department",
)
def read_authority_reports(
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    authority: User = Depends(require_roles("authority")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PaginatedResponse[AuthorityReportListItemOut]:
    """Return active assignments scoped strictly to caller or caller's department."""
    return list_authority_reports(
        db,
        authority=authority,
        status_filter=status,
        page=page,
        page_size=page_size,
        settings=settings,
    )


@router.get(
    "/reports/{report_id}",
    response_model=AuthorityReportDetailOut,
    summary="Inspect an assigned hazard report (authority only)",
)
def read_authority_report(
    report_id: uuid.UUID,
    authority: User = Depends(require_roles("authority")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AuthorityReportDetailOut:
    """Return detail view for a report assigned to the signed-in authority."""
    return get_authority_report_detail(
        db,
        report_id=report_id,
        authority=authority,
        settings=settings,
    )


@router.post(
    "/reports/{report_id}/start",
    response_model=ReportOut,
    summary="Start work on an assigned hazard report (assigned -> in_progress)",
)
def post_authority_start_report(
    report_id: uuid.UUID,
    payload: AuthorityStartRequest | None = None,
    authority: User = Depends(require_roles("authority")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ReportOut:
    """Transition an assigned report to `in_progress` by its authorized assignee."""
    return start_assigned_report(
        db,
        report_id=report_id,
        authority=authority,
        remarks=payload.remarks if payload is not None else None,
        settings=settings,
    )


@router.post(
    "/reports/{report_id}/resolve",
    response_model=ReportOut,
    summary="Resolve an in-progress hazard report with resolution notes (in_progress -> resolved)",
)
def post_authority_resolve_report(
    report_id: uuid.UUID,
    payload: AuthorityResolveRequest,
    authority: User = Depends(require_roles("authority")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ReportOut:
    """Transition an in-progress report to `resolved` with mandatory resolution notes >=10 chars."""
    return resolve_assigned_report(
        db,
        report_id=report_id,
        authority=authority,
        resolution_notes=payload.resolution_notes,
        settings=settings,
    )
