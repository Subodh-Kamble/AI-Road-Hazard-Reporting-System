"""Admin report work queue, status workflow, category correction, and assignment endpoints."""

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.v1.deps import require_roles
from app.core.config import Settings, get_settings
from app.database.session import get_db
from app.models.auth import User
from app.schemas.assignment import (
    AdminCategoryUpdateRequest,
    AdminReportDetailOut,
    AdminReportListItemOut,
    AdminStatusTransitionRequest,
    AssignmentCreateRequest,
    AssignmentOut,
    AssignmentUnassignRequest,
)
from app.schemas.common import PaginatedResponse
from app.schemas.report import ReportOut
from app.services.assignment_service import (
    admin_transition_status,
    admin_update_report_category,
    assign_report,
    get_admin_report_detail,
    list_admin_reports,
    unassign_report,
)

admin_queue_router = APIRouter(prefix="/admin", tags=["admin"])
admin_reports_router = APIRouter(prefix="/reports", tags=["admin"])
admin_assignments_router = APIRouter(prefix="/assignments", tags=["admin"])


@admin_queue_router.get(
    "/reports",
    response_model=PaginatedResponse[AdminReportListItemOut],
    summary="Filter and paginate all hazard reports (admin only)",
)
def read_admin_reports(
    status: str | None = Query(default=None),
    severity: str | None = Query(default=None),
    category: str | None = Query(default=None),
    department: uuid.UUID | None = Query(default=None),
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    search: str | None = Query(default=None),
    has_pending_duplicate: bool | None = Query(default=None),
    sort: Literal["priority", "created"] = Query(default="created"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PaginatedResponse[AdminReportListItemOut]:
    """Return filtered admin work queue ordered by priority or creation time."""
    return list_admin_reports(
        db,
        admin=admin,
        status_filter=status,
        severity_filter=severity,
        category_filter=category,
        department_id=department,
        date_from=date_from,
        date_to=date_to,
        search=search,
        has_pending_duplicate=has_pending_duplicate,
        sort=sort,
        page=page,
        page_size=page_size,
        settings=settings,
    )


@admin_queue_router.get(
    "/reports/{report_id}",
    response_model=AdminReportDetailOut,
    summary="Get complete admin report detail (report, reporter, AI, duplicates, votes, priority)",
)
def read_admin_report_detail(
    report_id: uuid.UUID,
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AdminReportDetailOut:
    """Aggregate complete administrative view of a hazard report."""
    return get_admin_report_detail(
        db,
        report_id=report_id,
        admin=admin,
        settings=settings,
    )


@admin_reports_router.post(
    "/{report_id}/status",
    response_model=ReportOut,
    summary="Transition report status through centralized status_service (admin only)",
)
def post_admin_report_status(
    report_id: uuid.UUID,
    payload: AdminStatusTransitionRequest,
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ReportOut:
    """Execute an audited status transition as administrator."""
    return admin_transition_status(
        db,
        report_id=report_id,
        admin=admin,
        payload=payload,
        settings=settings,
    )


@admin_reports_router.patch(
    "/{report_id}/category",
    response_model=ReportOut,
    summary="Correct report hazard category and recalculate priority (admin only)",
)
def patch_admin_report_category(
    report_id: uuid.UUID,
    payload: AdminCategoryUpdateRequest,
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ReportOut:
    """Update hazard category with audited reason and trigger priority recalculation."""
    return admin_update_report_category(
        db,
        report_id=report_id,
        admin=admin,
        payload=payload,
        settings=settings,
    )


@admin_reports_router.post(
    "/{report_id}/assignments",
    response_model=AssignmentOut,
    summary="Assign or reassign a hazard report to a department/authority (admin only)",
)
def post_report_assignment(
    report_id: uuid.UUID,
    payload: AssignmentCreateRequest,
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> AssignmentOut:
    """Atomically assign or reassign a report and update status via status_service."""
    return assign_report(
        db,
        report_id=report_id,
        admin=admin,
        payload=payload,
    )


@admin_assignments_router.delete(
    "/{assignment_id}",
    response_model=AssignmentOut,
    summary="End an active assignment and return report to verified (admin only)",
)
def delete_assignment(
    assignment_id: uuid.UUID,
    payload: AssignmentUnassignRequest,
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> AssignmentOut:
    """End an assignment cleanly while keeping its historical record and auditing reason."""
    return unassign_report(
        db,
        assignment_id=assignment_id,
        admin=admin,
        reason=payload.reason,
    )
