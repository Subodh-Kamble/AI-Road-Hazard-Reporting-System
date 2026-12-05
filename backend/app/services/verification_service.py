"""Community verification voting, eligibility rules, privacy, and priority hook."""

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from geoalchemy2 import Geometry
from sqlalchemy import cast, exists, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.core.config import Settings, get_settings
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    RateLimitError,
    ValidationError,
)
from app.models.auth import User
from app.models.hazard import HazardReport
from app.models.verification import CommunityVerification
from app.schemas.common import PaginatedResponse
from app.schemas.geo import NearbyReportOut
from app.schemas.verification import (
    VerificationCreateRequest,
    VerificationRecordOut,
    VerificationSummaryOut,
)
from app.services.geospatial_service import build_geography_point
from app.services.report_service import _assert_can_view_report, _to_report_out

logger = logging.getLogger("app.verification")

PostVerificationHook = Callable[[Session, HazardReport], None]

# Ordered hooks executed after a verification vote persists (e.g., priority recalculation).
post_verification_hooks: list[PostVerificationHook] = []


def register_post_verification_hook(hook: PostVerificationHook) -> None:
    """Append a post-verification hook if not already registered."""
    if hook not in post_verification_hooks:
        post_verification_hooks.append(hook)


def _run_post_verification_hooks(db: Session, report: HazardReport) -> None:
    """Execute registered post-verification hooks in order without breaking voting."""
    for hook in list(post_verification_hooks):
        try:
            hook(db, report)
        except Exception as exc:
            logger.error(
                "Post-verification hook failed hook=%s error_type=%s",
                getattr(hook, "__name__", type(hook).__name__),
                type(exc).__name__,
            )


def compute_confidence(*, confirms: int, disputes: int) -> float:
    """Compute Laplace-smoothed community confidence: (confirms + 1) / (confirms + disputes + 2)."""
    return round((confirms + 1) / (confirms + disputes + 2), 4)


def _account_meets_min_age(user: User, *, min_age_minutes: int, now: datetime) -> bool:
    if min_age_minutes <= 0:
        return True
    created = user.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return (now - created) >= timedelta(minutes=min_age_minutes)


def _recent_vote_count(db: Session, *, user_id: uuid.UUID, now: datetime) -> int:
    cutoff = now - timedelta(hours=24)
    return int(
        db.scalar(
            select(func.count(CommunityVerification.id)).where(
                CommunityVerification.user_id == user_id,
                CommunityVerification.created_at >= cutoff,
            )
        )
        or 0
    )


def _build_summary(
    db: Session,
    *,
    report_id: uuid.UUID,
    viewer: User,
) -> VerificationSummaryOut:
    rows = db.execute(
        select(CommunityVerification, User.name)
        .join(User, CommunityVerification.user_id == User.id)
        .where(CommunityVerification.report_id == report_id)
        .order_by(CommunityVerification.created_at.asc(), CommunityVerification.id.asc())
    ).all()

    confirms = sum(1 for row, _ in rows if row.vote == "confirm")
    disputes = sum(1 for row, _ in rows if row.vote == "dispute")
    total_votes = confirms + disputes
    confidence = compute_confidence(confirms=confirms, disputes=disputes)

    my_vote: str | None = None
    for row, _ in rows:
        if row.user_id == viewer.id:
            my_vote = row.vote
            break

    is_admin = viewer.role is not None and viewer.role.name == "admin"
    records = (
        [
            VerificationRecordOut(
                id=row.id,
                user_id=row.user_id,
                voter_name=voter_name,
                vote=row.vote,
                comment=row.comment,
                distance_m=round(float(row.distance_m), 2),
                created_at=row.created_at,
            )
            for row, voter_name in rows
        ]
        if is_admin
        else None
    )

    return VerificationSummaryOut(
        report_id=report_id,
        confirms=confirms,
        disputes=disputes,
        total_votes=total_votes,
        confidence=confidence,
        my_vote=my_vote,  # type: ignore[arg-type]
        records=records,
    )


def list_eligible_reports(
    db: Session,
    *,
    voter: User,
    latitude: float,
    longitude: float,
    page: int = 1,
    page_size: int = 20,
    settings: Settings | None = None,
) -> PaginatedResponse[NearbyReportOut]:
    """Return paginated reports the signed-in citizen is currently eligible to verify."""
    resolved = settings or get_settings()
    origin = build_geography_point(latitude, longitude)
    now = datetime.now(UTC)

    if not _account_meets_min_age(
        voter,
        min_age_minutes=resolved.VERIFICATION_MIN_ACCOUNT_AGE_MINUTES,
        now=now,
    ):
        return PaginatedResponse(items=[], total=0, page=page, page_size=page_size)

    if _recent_vote_count(db, user_id=voter.id, now=now) >= resolved.VERIFICATION_MAX_VOTES_PER_24H:
        return PaginatedResponse(items=[], total=0, page=page, page_size=page_size)

    conditions = [
        HazardReport.deleted_at.is_(None),
        HazardReport.duplicate_of_id.is_(None),
        HazardReport.user_id != voter.id,
        HazardReport.status.in_(resolved.VERIFICATION_ELIGIBLE_STATUSES),
        func.ST_DWithin(HazardReport.location, origin, resolved.VERIFICATION_RADIUS_M),
        ~exists(
            select(CommunityVerification.id).where(
                CommunityVerification.report_id == HazardReport.id,
                CommunityVerification.user_id == voter.id,
            )
        ),
    ]

    total = int(db.scalar(select(func.count(HazardReport.id)).where(*conditions)) or 0)
    if total == 0:
        return PaginatedResponse(items=[], total=0, page=page, page_size=page_size)

    distance_expr = func.ST_Distance(HazardReport.location, origin)
    rows = db.execute(
        select(
            HazardReport,
            func.ST_Y(cast(HazardReport.location, Geometry)).label("latitude"),
            func.ST_X(cast(HazardReport.location, Geometry)).label("longitude"),
            distance_expr.label("distance_m"),
        )
        .options(joinedload(HazardReport.category), joinedload(HazardReport.images))
        .where(*conditions)
        .order_by(distance_expr.asc(), HazardReport.created_at.desc(), HazardReport.id.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).unique().all()

    items = [
        NearbyReportOut(
            **_to_report_out(
                report,
                latitude=float(lat),
                longitude=float(lng),
                viewer_id=voter.id,
                api_prefix=resolved.API_V1_PREFIX,
            ).model_dump(),
            distance_m=round(float(dist), 2),
        )
        for report, lat, lng, dist in rows
    ]

    return PaginatedResponse(items=items, total=total, page=page, page_size=page_size)


def cast_verification(
    db: Session,
    *,
    report_id: uuid.UUID,
    voter: User,
    payload: VerificationCreateRequest,
    settings: Settings | None = None,
) -> VerificationSummaryOut:
    """Validate eligibility, store a verification vote without exact coordinates, and run hooks."""
    resolved = settings or get_settings()

    if payload.vote == "dispute" and not payload.comment:
        raise ValidationError("A comment is required when disputing a hazard report.")

    voter_point = build_geography_point(payload.latitude, payload.longitude)
    row = db.execute(
        select(
            HazardReport,
            func.ST_Distance(HazardReport.location, voter_point).label("distance_m"),
        ).where(
            HazardReport.id == report_id,
            HazardReport.deleted_at.is_(None),
        )
    ).first()
    if row is None:
        raise NotFoundError("Hazard report not found.")

    report, raw_distance_m = row
    distance_m = float(raw_distance_m)

    if report.user_id == voter.id:
        raise ForbiddenError(
            "You cannot verify your own hazard report.",
            code="OWN_REPORT_VOTE_FORBIDDEN",
        )

    if report.duplicate_of_id is not None:
        raise ConflictError(
            "Linked duplicate reports cannot be verified directly.",
            code="DUPLICATE_REPORT_VOTE_BLOCKED",
        )

    if report.status not in resolved.VERIFICATION_ELIGIBLE_STATUSES:
        raise ConflictError(
            f"Reports with status '{report.status}' cannot be community verified.",
            code="REPORT_NOT_VERIFIABLE",
        )

    existing_vote = db.scalar(
        select(CommunityVerification.id).where(
            CommunityVerification.report_id == report.id,
            CommunityVerification.user_id == voter.id,
        )
    )
    if existing_vote is not None:
        raise ConflictError(
            "You have already voted on this hazard report.",
            code="ALREADY_VOTED",
        )

    now = datetime.now(UTC)
    if not _account_meets_min_age(
        voter,
        min_age_minutes=resolved.VERIFICATION_MIN_ACCOUNT_AGE_MINUTES,
        now=now,
    ):
        raise ForbiddenError(
            f"Your account must be at least {resolved.VERIFICATION_MIN_ACCOUNT_AGE_MINUTES} "
            "minutes old to verify reports.",
            code="ACCOUNT_TOO_NEW",
        )

    if _recent_vote_count(db, user_id=voter.id, now=now) >= resolved.VERIFICATION_MAX_VOTES_PER_24H:
        raise RateLimitError(
            "Daily community verification limit reached. Please try again later."
        )

    if distance_m > float(resolved.VERIFICATION_RADIUS_M):
        raise ValidationError(
            f"You must be within {int(resolved.VERIFICATION_RADIUS_M)} meters "
            "of the hazard to verify it.",
            code="VOTER_TOO_FAR",
        )

    verification = CommunityVerification(
        report_id=report.id,
        user_id=voter.id,
        vote=payload.vote,
        comment=payload.comment,
        distance_m=distance_m,
    )
    db.add(verification)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ConflictError(
            "You have already voted on this hazard report.",
            code="ALREADY_VOTED",
        ) from None

    _run_post_verification_hooks(db, report)
    return _build_summary(db, report_id=report.id, viewer=voter)


def get_report_verifications(
    db: Session,
    *,
    report_id: uuid.UUID,
    viewer: User,
) -> VerificationSummaryOut:
    """Return vote counts, Laplace confidence, caller vote, and admin-only voter records."""
    report = db.scalar(select(HazardReport).where(HazardReport.id == report_id))
    if report is None:
        raise NotFoundError("Hazard report not found.")

    _assert_can_view_report(db, report, viewer)
    return _build_summary(db, report_id=report.id, viewer=viewer)
