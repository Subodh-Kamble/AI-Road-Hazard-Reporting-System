"""Admin duplicate detection review and duplicate-link endpoints."""

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.v1.deps import require_roles
from app.core.config import Settings, get_settings
from app.database.session import get_db
from app.models.auth import User
from app.schemas.common import PaginatedResponse
from app.schemas.duplicate import (
    DuplicateDecisionOut,
    DuplicateDecisionRequest,
    DuplicateLinkDeleteOut,
    DuplicateMatchOut,
    ReportDuplicatesOut,
)
from app.services.duplicate_service import (
    decide_duplicate_match,
    get_report_duplicates,
    list_duplicate_matches,
    unlink_duplicate_report,
)

duplicates_router = APIRouter(prefix="/duplicates", tags=["duplicates"])
report_duplicates_router = APIRouter(prefix="/reports", tags=["duplicates"])


@duplicates_router.get(
    "",
    response_model=PaginatedResponse[DuplicateMatchOut],
    summary="List duplicate candidate matches (admin only)",
)
def read_duplicate_matches(
    decision: Literal["pending", "confirmed", "dismissed"] | None = Query(default="pending"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PaginatedResponse[DuplicateMatchOut]:
    """List duplicate candidate matches filtered by decision status."""
    return list_duplicate_matches(
        db,
        decision=decision,
        page=page,
        page_size=page_size,
        settings=settings,
    )


@duplicates_router.post(
    "/{match_id}/decision",
    response_model=DuplicateDecisionOut,
    summary="Confirm or dismiss a duplicate candidate match (admin only)",
)
def post_duplicate_decision(
    match_id: uuid.UUID,
    payload: DuplicateDecisionRequest,
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> DuplicateDecisionOut:
    """Apply an admin review decision (`confirmed` or `dismissed`) to a duplicate match."""
    return decide_duplicate_match(
        db,
        match_id=match_id,
        decision=payload.decision,
        admin=admin,
        settings=settings,
    )


@report_duplicates_router.get(
    "/{report_id}/duplicates",
    response_model=ReportDuplicatesOut,
    summary="Inspect duplicate candidate pairs side by side for a report (admin only)",
)
def read_report_duplicates(
    report_id: uuid.UUID,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ReportDuplicatesOut:
    """Return side-by-side summaries for a report and all matched duplicate candidates."""
    return get_report_duplicates(db, report_id=report_id, settings=settings)


@report_duplicates_router.delete(
    "/{report_id}/duplicate-link",
    response_model=DuplicateLinkDeleteOut,
    summary="Unlink a report from its confirmed duplicate primary (admin only)",
)
def delete_report_duplicate_link(
    report_id: uuid.UUID,
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> DuplicateLinkDeleteOut:
    """Clear duplicate_of_id on a report and audit the admin unlink decision."""
    return unlink_duplicate_report(db, report_id=report_id, admin=admin)
