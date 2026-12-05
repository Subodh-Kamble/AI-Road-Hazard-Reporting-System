"""AI image analysis pipeline, verdict computation, post-analysis hooks, and reconciliation."""

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.ai.base import Detection, DetectorUnavailable, HazardDetector
from app.ai.factory import get_detector
from app.ai.preprocessing import assess_image_quality, decode_image_bytes
from app.core.config import Settings, get_settings
from app.core.exceptions import NotFoundError
from app.database.session import get_session_factory
from app.models.ai import AIAnalysis, AIDetection
from app.models.auth import User
from app.models.hazard import HazardCategory, HazardReport, ReportImage
from app.schemas.analysis import AIDetectionOut, ImageAnalysisOut, ReportAnalysisOut
from app.services.audit_service import record_audit_log
from app.services.report_service import _assert_can_view_report
from app.storage.base import StorageBackend
from app.storage.local import get_local_storage

logger = logging.getLogger("app.analysis")

PostAnalysisHook = Callable[[Session, HazardReport], None]

# Ordered hooks executed after analysis completes (e.g., duplicate checks, priority scoring).
post_analysis_hooks: list[PostAnalysisHook] = []


def register_post_analysis_hook(hook: PostAnalysisHook) -> None:
    """Append a post-analysis hook if not already registered."""
    if hook not in post_analysis_hooks:
        post_analysis_hooks.append(hook)


def _run_post_analysis_hooks(db: Session, report: HazardReport) -> None:
    """Execute registered post_analysis hooks in order without failing the pipeline."""
    for hook in list(post_analysis_hooks):
        try:
            hook(db, report)
        except Exception as exc:
            logger.error(
                "Post-analysis hook failed hook=%s error_type=%s",
                getattr(hook, "__name__", type(hook).__name__),
                type(exc).__name__,
            )


def _compute_verdict(
    *,
    detections: list[Detection],
    category: HazardCategory,
    confidence_threshold: float,
) -> str:
    """Determine match/mismatch/uncertain from detections and category support."""
    if not category.ai_supported:
        return "uncertain"

    confident = [det for det in detections if float(det.confidence) >= confidence_threshold]
    if not confident:
        return "uncertain"

    target_code = category.code.strip().lower()
    if any(det.class_label.strip().lower() == target_code for det in confident):
        return "match"
    return "mismatch"


def _is_valid_detection_box(det: Detection) -> bool:
    return (
        0.0 <= det.confidence <= 1.0
        and 0.0 <= det.x_min < det.x_max <= 1.0
        and 0.0 <= det.y_min < det.y_max <= 1.0
    )


def _process_single_analysis(
    db: Session,
    *,
    analysis: AIAnalysis,
    image: ReportImage,
    report: HazardReport,
    detector: HazardDetector,
    storage: StorageBackend,
    settings: Settings,
) -> None:
    """Run quality checks and HazardDetector on one image and update its AIAnalysis row."""
    try:
        with storage.open(image.storage_key) as handle:
            raw_bytes = handle.read()
        cv_image = decode_image_bytes(raw_bytes)
        analysis.quality_flags = assess_image_quality(cv_image, settings=settings)
    except Exception as exc:
        analysis.state = "failed"
        analysis.verdict = "unavailable"
        analysis.error_message = f"Image preprocessing failed ({type(exc).__name__})."
        return

    try:
        result = detector.detect(cv_image)
    except DetectorUnavailable as exc:
        analysis.state = "unavailable"
        analysis.verdict = "unavailable"
        analysis.error_message = str(exc) or "AI detector unavailable."
        return
    except Exception as exc:
        analysis.state = "failed"
        analysis.verdict = "unavailable"
        analysis.error_message = f"Detector execution failed ({type(exc).__name__})."
        return

    analysis.model_name = result.model_name
    analysis.model_version = result.model_version
    analysis.inference_ms = max(0, int(result.inference_ms))
    analysis.error_message = None

    valid_detections: list[Detection] = []
    for det in result.detections:
        if not _is_valid_detection_box(det):
            continue
        valid_detections.append(det)
        db.add(
            AIDetection(
                analysis_id=analysis.id,
                class_label=det.class_label,
                confidence=Decimal(str(round(det.confidence, 4))),
                x_min=float(det.x_min),
                y_min=float(det.y_min),
                x_max=float(det.x_max),
                y_max=float(det.y_max),
            )
        )

    analysis.verdict = _compute_verdict(
        detections=valid_detections,
        category=report.category,
        confidence_threshold=settings.AI_CONFIDENCE_THRESHOLD,
    )
    analysis.state = "completed"


def analyze_report(
    db: Session,
    report_id: uuid.UUID,
    *,
    detector: HazardDetector | None = None,
    storage: StorageBackend | None = None,
    settings: Settings | None = None,
) -> list[AIAnalysis]:
    """Create pending analyses for all report images, run checks + detector, and run hooks."""
    resolved_settings = settings or get_settings()
    resolved_storage = storage or get_local_storage(resolved_settings)
    resolved_detector = detector or get_detector(resolved_settings)

    report = db.scalar(
        select(HazardReport)
        .options(joinedload(HazardReport.category), joinedload(HazardReport.images))
        .where(HazardReport.id == report_id, HazardReport.deleted_at.is_(None))
    )
    if report is None:
        return []

    ordered_images = sorted(report.images, key=lambda img: (img.created_at, img.id))
    if not ordered_images:
        return []

    analyses: list[AIAnalysis] = []
    for img in ordered_images:
        row = AIAnalysis(image_id=img.id, state="pending")
        db.add(row)
        analyses.append(row)
    db.commit()

    for row, img in zip(analyses, ordered_images, strict=True):
        _process_single_analysis(
            db,
            analysis=row,
            image=img,
            report=report,
            detector=resolved_detector,
            storage=resolved_storage,
            settings=resolved_settings,
        )
    db.commit()

    _run_post_analysis_hooks(db, report)
    return analyses


def run_report_analysis_task(
    report_id: uuid.UUID,
    *,
    session_factory: Callable[[], Session] | None = None,
    detector: HazardDetector | None = None,
    storage: StorageBackend | None = None,
    settings: Settings | None = None,
) -> None:
    """BackgroundTask entrypoint using its own independent database session."""
    resolved_factory = session_factory or get_session_factory()
    try:
        with resolved_factory() as db:
            analyze_report(
                db,
                report_id,
                detector=detector,
                storage=storage,
                settings=settings,
            )
    except Exception as exc:
        logger.error(
            "Background analysis task failed report_id=%s error_type=%s",
            report_id,
            type(exc).__name__,
        )


def get_report_analysis(
    db: Session,
    *,
    report_id: uuid.UUID,
    viewer: User,
) -> ReportAnalysisOut:
    """Return latest AI analysis per image for a report, enforcing report visibility rules."""
    report = db.scalar(
        select(HazardReport)
        .options(joinedload(HazardReport.images))
        .where(HazardReport.id == report_id)
    )
    if report is None:
        raise NotFoundError("Hazard report not found.")

    _assert_can_view_report(db, report, viewer)

    ordered_images = sorted(report.images, key=lambda img: (img.created_at, img.id))
    latest_analyses: list[ImageAnalysisOut] = []
    for img in ordered_images:
        row = db.scalar(
            select(AIAnalysis)
            .options(joinedload(AIAnalysis.detections))
            .where(AIAnalysis.image_id == img.id)
            .order_by(AIAnalysis.created_at.desc(), AIAnalysis.id.desc())
        )
        if row is None:
            continue
        sorted_detections = sorted(
            row.detections,
            key=lambda det: (-float(det.confidence), det.id),
        )
        latest_analyses.append(
            ImageAnalysisOut(
                id=row.id,
                image_id=row.image_id,
                state=row.state,
                verdict=row.verdict,
                model_name=row.model_name,
                model_version=row.model_version,
                quality_flags=row.quality_flags,
                inference_ms=row.inference_ms,
                error_message=row.error_message,
                detections=[AIDetectionOut.model_validate(d) for d in sorted_detections],
                created_at=row.created_at,
                updated_at=row.updated_at,
            )
        )

    return ReportAnalysisOut(report_id=report.id, analyses=latest_analyses)


def queue_analysis_rerun(
    db: Session,
    *,
    report_id: uuid.UUID,
    admin: User,
) -> HazardReport:
    """Validate target report and audit an admin-triggered AI analysis rerun."""
    report = db.scalar(
        select(HazardReport).where(
            HazardReport.id == report_id,
            HazardReport.deleted_at.is_(None),
        )
    )
    if report is None:
        raise NotFoundError("Hazard report not found.")

    record_audit_log(
        db,
        actor_id=admin.id,
        action="analysis.rerun",
        entity_type="hazard_report",
        entity_id=report.id,
        details={"report_id": str(report.id)},
    )
    db.commit()
    return report


def reprocess_stale_pending_analyses(
    db: Session,
    *,
    older_than_minutes: int | None = None,
    detector: HazardDetector | None = None,
    storage: StorageBackend | None = None,
    settings: Settings | None = None,
) -> int:
    """Reconcile pending AI analyses older than configured threshold minutes."""
    resolved_settings = settings or get_settings()
    resolved_storage = storage or get_local_storage(resolved_settings)
    resolved_detector = detector or get_detector(resolved_settings)
    minutes = (
        older_than_minutes
        if older_than_minutes is not None
        else resolved_settings.AI_REPROCESS_STALE_MINUTES
    )
    cutoff = datetime.now(UTC) - timedelta(minutes=minutes)

    rows = db.execute(
        select(AIAnalysis, ReportImage, HazardReport)
        .join(ReportImage, AIAnalysis.image_id == ReportImage.id)
        .join(HazardReport, ReportImage.report_id == HazardReport.id)
        .options(joinedload(HazardReport.category))
        .where(
            AIAnalysis.state == "pending",
            AIAnalysis.created_at <= cutoff,
            HazardReport.deleted_at.is_(None),
        )
        .order_by(AIAnalysis.created_at.asc())
    ).unique().all()

    if not rows:
        return 0

    affected_reports: dict[uuid.UUID, HazardReport] = {}
    for analysis, image, report in rows:
        _process_single_analysis(
            db,
            analysis=analysis,
            image=image,
            report=report,
            detector=resolved_detector,
            storage=resolved_storage,
            settings=resolved_settings,
        )
        affected_reports[report.id] = report

    db.commit()

    for report in affected_reports.values():
        _run_post_analysis_hooks(db, report)

    return len(rows)


def _register_default_post_analysis_hooks() -> None:
    """Register default post-analysis hooks on module initialization."""
    from app.services.duplicate_service import detect_duplicates_hook

    register_post_analysis_hook(detect_duplicates_hook)


_register_default_post_analysis_hooks()
