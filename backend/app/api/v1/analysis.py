"""AI hazard analysis inspection and admin rerun endpoints."""

import uuid
from collections.abc import Callable

from fastapi import APIRouter, BackgroundTasks, Depends, status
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
from app.schemas.analysis import AnalysisRerunResponse, ReportAnalysisOut
from app.services.analysis_service import (
    get_report_analysis,
    queue_analysis_rerun,
    run_report_analysis_task,
)

router = APIRouter(prefix="/reports", tags=["analysis"])


@router.get(
    "/{report_id}/analysis",
    response_model=ReportAnalysisOut,
    summary="Get latest AI analysis and quality flags for a hazard report",
)
def read_report_analysis(
    report_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ReportAnalysisOut:
    """Return latest AI analysis results using the same visibility rules as the report."""
    return get_report_analysis(db, report_id=report_id, viewer=current_user)


@router.post(
    "/{report_id}/analysis/rerun",
    response_model=AnalysisRerunResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue an AI analysis rerun for a hazard report (admin only)",
)
def rerun_report_analysis(
    report_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    detector: HazardDetector = Depends(get_detector_dep),
    session_factory: Callable[[], Session] = Depends(get_background_session_factory),
) -> AnalysisRerunResponse:
    """Validate report, record admin audit log, and schedule background AI analysis."""
    queue_analysis_rerun(db, report_id=report_id, admin=admin)
    background_tasks.add_task(
        run_report_analysis_task,
        report_id,
        session_factory=session_factory,
        detector=detector,
        settings=settings,
    )
    return AnalysisRerunResponse(
        message="AI analysis rerun queued.",
        report_id=report_id,
    )
