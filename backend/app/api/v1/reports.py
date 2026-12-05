"""Hazard reporting endpoints (submission, retrieval, editing, history, image streaming)."""

import uuid
from collections.abc import Callable, Iterator
from typing import BinaryIO, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Query, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.ai.base import HazardDetector
from app.api.v1.deps import (
    get_background_session_factory,
    get_current_user,
    get_detector_dep,
    require_roles,
)
from app.core.config import Settings, get_settings
from app.database.session import get_db
from app.models.auth import User
from app.schemas.common import PaginatedResponse
from app.schemas.report import (
    ReportOut,
    ReportStatusHistoryOut,
    ReportUpdateRequest,
)
from app.services.analysis_service import run_report_analysis_task
from app.services.report_service import (
    create_report,
    delete_own_report,
    get_report,
    get_report_history,
    list_my_reports,
    open_report_image_stream,
    update_own_report,
)

router = APIRouter(prefix="/reports", tags=["reports"])

_STREAM_CHUNK_SIZE = 64 * 1024


def _stream_and_close(handle: BinaryIO) -> Iterator[bytes]:
    """Yield binary chunks from handle and guarantee closure."""
    try:
        while True:
            chunk = handle.read(_STREAM_CHUNK_SIZE)
            if not chunk:
                break
            yield chunk
    finally:
        handle.close()


@router.post(
    "",
    response_model=ReportOut,
    status_code=status.HTTP_201_CREATED,
    summary="Submit a road hazard report with 1-3 photos (citizen only)",
)
def submit_report(
    background_tasks: BackgroundTasks,
    category_id: int = Form(...),
    description: str = Form(...),
    latitude: float = Form(...),
    longitude: float = Form(...),
    location_source: Literal["gps", "manual"] = Form(...),
    location_accuracy_m: float | None = Form(default=None),
    address_text: str | None = Form(default=None),
    images: list[UploadFile] = File(...),
    current_user: User = Depends(require_roles("citizen")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    detector: HazardDetector = Depends(get_detector_dep),
    session_factory: Callable[[], Session] = Depends(get_background_session_factory),
) -> ReportOut:
    """Create a hazard report, store validated images, and schedule background AI analysis."""
    report_out = create_report(
        db,
        current_user=current_user,
        category_id=category_id,
        description=description,
        latitude=latitude,
        longitude=longitude,
        location_source=location_source,
        location_accuracy_m=location_accuracy_m,
        address_text=address_text,
        images=images,
        settings=settings,
    )
    background_tasks.add_task(
        run_report_analysis_task,
        report_out.id,
        session_factory=session_factory,
        detector=detector,
        settings=settings,
    )
    return report_out


@router.get(
    "/mine",
    response_model=PaginatedResponse[ReportOut],
    summary="List reports submitted by the signed-in user",
)
def get_my_reports(
    status_filter: str | None = Query(default=None, alias="status"),
    category: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PaginatedResponse[ReportOut]:
    """Return paginated reports owned by the authenticated user."""
    return list_my_reports(
        db,
        current_user=current_user,
        status_filter=status_filter,
        category_id=category,
        page=page,
        page_size=page_size,
        api_prefix=settings.API_V1_PREFIX,
    )


@router.get(
    "/{report_id}",
    response_model=ReportOut,
    summary="Get hazard report details",
)
def read_report(
    report_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ReportOut:
    """Retrieve a report if authorized by role, assignment, and report status."""
    return get_report(
        db,
        report_id=report_id,
        viewer=current_user,
        api_prefix=settings.API_V1_PREFIX,
    )


@router.patch(
    "/{report_id}",
    response_model=ReportOut,
    summary="Edit own report while submitted",
)
def patch_report(
    report_id: uuid.UUID,
    payload: ReportUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ReportOut:
    """Allow report owner to update description, category, or address_text while submitted."""
    return update_own_report(
        db,
        report_id=report_id,
        current_user=current_user,
        payload=payload,
        api_prefix=settings.API_V1_PREFIX,
    )


@router.delete(
    "/{report_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete own report while submitted",
)
def delete_report(
    report_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    """Soft-delete a report owned by the caller while its status is 'submitted'."""
    delete_own_report(db, report_id=report_id, current_user=current_user)


@router.get(
    "/{report_id}/history",
    response_model=list[ReportStatusHistoryOut],
    summary="Get chronological status history for a hazard report",
)
def read_report_history(
    report_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[ReportStatusHistoryOut]:
    """Return status transitions ordered chronologically."""
    return get_report_history(db, report_id=report_id, viewer=current_user)


@router.get(
    "/{report_id}/images/{image_id}",
    summary="Stream an authorized hazard report image",
)
def read_report_image(
    report_id: uuid.UUID,
    image_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> StreamingResponse:
    """Authorize access to the parent report and stream the stored image."""
    image, handle = open_report_image_stream(
        db,
        report_id=report_id,
        image_id=image_id,
        viewer=current_user,
        settings=settings,
    )
    return StreamingResponse(
        _stream_and_close(handle),
        media_type=image.mime_type,
        headers={
            "Content-Disposition": "inline",
            "Cache-Control": "private, max-age=3600",
        },
    )
