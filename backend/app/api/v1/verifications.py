"""Community verification eligibility, vote casting, and summary endpoints."""

import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.v1.deps import get_current_user, require_roles
from app.core.config import Settings, get_settings
from app.database.session import get_db
from app.models.auth import User
from app.schemas.common import PaginatedResponse
from app.schemas.geo import NearbyReportOut
from app.schemas.verification import VerificationCreateRequest, VerificationSummaryOut
from app.services.verification_service import (
    cast_verification,
    get_report_verifications,
    list_eligible_reports,
)

verifications_router = APIRouter(prefix="/verifications", tags=["verifications"])
report_verifications_router = APIRouter(prefix="/reports", tags=["verifications"])


@verifications_router.get(
    "/eligible",
    response_model=PaginatedResponse[NearbyReportOut],
    summary="List nearby reports eligible for community verification (citizen only)",
)
def read_eligible_verifications(
    lat: float = Query(..., ge=-90.0, le=90.0, description="Voter latitude (-90..90)"),
    lng: float = Query(..., ge=-180.0, le=180.0, description="Voter longitude (-180..180)"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    citizen: User = Depends(require_roles("citizen")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PaginatedResponse[NearbyReportOut]:
    """List reports within eligibility radius that the caller may verify."""
    return list_eligible_reports(
        db,
        voter=citizen,
        latitude=lat,
        longitude=lng,
        page=page,
        page_size=page_size,
        settings=settings,
    )


@report_verifications_router.post(
    "/{report_id}/verifications",
    response_model=VerificationSummaryOut,
    status_code=status.HTTP_201_CREATED,
    summary="Submit a confirm or dispute community verification vote (citizen only)",
)
def create_report_verification(
    report_id: uuid.UUID,
    payload: VerificationCreateRequest,
    citizen: User = Depends(require_roles("citizen")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> VerificationSummaryOut:
    """Cast an immutable confirm or dispute verification vote on a nearby report."""
    return cast_verification(
        db,
        report_id=report_id,
        voter=citizen,
        payload=payload,
        settings=settings,
    )


@report_verifications_router.get(
    "/{report_id}/verifications",
    response_model=VerificationSummaryOut,
    summary="Get community verification counts and confidence (admin sees individual records)",
)
def read_report_verifications(
    report_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> VerificationSummaryOut:
    """Return aggregate counts, confidence, caller vote, and admin-only record list."""
    return get_report_verifications(db, report_id=report_id, viewer=current_user)
