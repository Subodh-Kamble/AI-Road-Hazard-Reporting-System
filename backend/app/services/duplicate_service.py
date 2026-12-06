"""Duplicate hazard detection, explainable scoring, admin review, and linking service."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from geoalchemy2 import Geometry
from sqlalchemy import and_, cast, func, or_, select, update
from sqlalchemy.orm import Session, joinedload

from app.ai.similarity import compute_phash, phash_hamming_distance
from app.core.config import Settings, get_settings
from app.core.exceptions import ConflictError, NotFoundError
from app.models.auth import User
from app.models.hazard import HazardReport, ReportImage
from app.models.verification import DuplicateMatch
from app.models.workflow import AuthorityAssignment
from app.schemas.common import PaginatedResponse
from app.schemas.duplicate import (
    DuplicateDecisionOut,
    DuplicateFactorsOut,
    DuplicateLinkDeleteOut,
    DuplicateMatchOut,
    DuplicateReportSummaryOut,
    ReportDuplicatePairOut,
    ReportDuplicatesOut,
)
from app.schemas.report import CategoryBrief, ReportImageOut
from app.services.audit_service import record_audit_log
from app.storage.base import StorageBackend
from app.storage.local import get_local_storage


def _serialize_report_summary(
    report: HazardReport,
    *,
    latitude: float,
    longitude: float,
    api_prefix: str = "/api/v1",
) -> DuplicateReportSummaryOut:
    sorted_images = sorted(report.images, key=lambda img: (img.created_at, img.id))
    return DuplicateReportSummaryOut(
        id=report.id,
        category=CategoryBrief.model_validate(report.category),
        description=report.description,
        latitude=float(latitude),
        longitude=float(longitude),
        address_text=report.address_text,
        status=report.status,
        severity=report.severity,
        priority_score=report.priority_score,
        duplicate_of_id=report.duplicate_of_id,
        images=[
            ReportImageOut(
                id=img.id,
                url=f"{api_prefix}/reports/{report.id}/images/{img.id}",
                width=img.width,
                height=img.height,
            )
            for img in sorted_images
        ],
        created_at=report.created_at,
        updated_at=report.updated_at,
    )


def compute_duplicate_score(
    *,
    report: HazardReport,
    candidate: HazardReport,
    distance_m: float,
    settings: Settings,
) -> tuple[float, float | None, dict[str, Any]]:
    """Compute explainable weighted similarity factors and total duplicate score (0..1)."""
    radius_m = float(settings.DUPLICATE_RADIUS_M)
    window_days = float(settings.DUPLICATE_WINDOW_DAYS)

    distance_score = max(0.0, min(1.0, 1.0 - (float(distance_m) / radius_m)))
    age_gap_days = abs((report.created_at - candidate.created_at).total_seconds()) / 86400.0
    time_score = max(0.0, min(1.0, 1.0 - (age_gap_days / window_days)))
    category_score = 1.0 if report.category_id == candidate.category_id else 0.0

    exact_copy = any(
        img_a.sha256 == img_b.sha256
        for img_a in report.images
        for img_b in candidate.images
    )

    hamming_distances = [
        phash_hamming_distance(img_a.phash, img_b.phash)
        for img_a in report.images
        for img_b in candidate.images
        if img_a.phash and img_b.phash
    ]
    if hamming_distances:
        min_hamming: int | None = min(hamming_distances)
        image_score: float | None = max(0.0, min(1.0, 1.0 - (min_hamming / 64.0)))
    else:
        min_hamming = None
        image_score = None

    w_dist = float(settings.DUPLICATE_WEIGHT_DISTANCE)
    w_img = float(settings.DUPLICATE_WEIGHT_IMAGE)
    w_cat = float(settings.DUPLICATE_WEIGHT_CATEGORY)
    w_time = float(settings.DUPLICATE_WEIGHT_TIME)

    if image_score is not None:
        weight_sum = w_dist + w_img + w_cat + w_time
        if weight_sum <= 0.0:
            raise ValueError("Duplicate scoring weights must sum to a positive value.")
        weights_used = {
            "distance": round(w_dist / weight_sum, 6),
            "image": round(w_img / weight_sum, 6),
            "category": round(w_cat / weight_sum, 6),
            "time": round(w_time / weight_sum, 6),
        }
        rescaled = False
        total_score = (
            weights_used["distance"] * distance_score
            + weights_used["image"] * image_score
            + weights_used["category"] * category_score
            + weights_used["time"] * time_score
        )
    else:
        available_sum = w_dist + w_cat + w_time
        if available_sum <= 0.0:
            raise ValueError("Non-image duplicate weights must sum to a positive value.")
        weights_used = {
            "distance": round(w_dist / available_sum, 6),
            "image": 0.0,
            "category": round(w_cat / available_sum, 6),
            "time": round(w_time / available_sum, 6),
        }
        rescaled = True
        total_score = (
            weights_used["distance"] * distance_score
            + weights_used["category"] * category_score
            + weights_used["time"] * time_score
        )

    total_score = max(0.0, min(1.0, total_score))
    factors: dict[str, Any] = {
        "distance_m": round(float(distance_m), 4),
        "distance_score": round(distance_score, 4),
        "image_score": round(image_score, 4) if image_score is not None else None,
        "min_hamming_distance": min_hamming,
        "category_score": round(category_score, 4),
        "age_gap_days": round(age_gap_days, 4),
        "time_score": round(time_score, 4),
        "exact_copy": exact_copy,
        "rescaled": rescaled,
        "weights_used": weights_used,
    }
    return total_score, image_score, factors


def _backfill_missing_hashes(
    db: Session,
    images: list[ReportImage],
    storage: StorageBackend,
) -> None:
    """Compute and stage 64-bit pHash on images missing phash when file bytes exist."""
    for img in images:
        if img.phash:
            continue
        if not storage.exists(img.storage_key):
            continue
        with storage.open(img.storage_key) as handle:
            img.phash = compute_phash(handle.read())
    db.flush()


def backfill_missing_phashes(
    db: Session,
    *,
    storage: StorageBackend | None = None,
    settings: Settings | None = None,
) -> int:
    """Backfill 64-bit pHash values for all report_images where phash is NULL."""
    resolved_settings = settings or get_settings()
    resolved_storage = storage or get_local_storage(resolved_settings)

    rows = db.scalars(
        select(ReportImage)
        .where(ReportImage.phash.is_(None))
        .order_by(ReportImage.created_at.asc())
    ).all()
    if not rows:
        return 0

    updated = 0
    for img in rows:
        if not resolved_storage.exists(img.storage_key):
            continue
        with resolved_storage.open(img.storage_key) as handle:
            img.phash = compute_phash(handle.read())
            updated += 1

    db.commit()
    return updated


def detect_duplicates_for_report(
    db: Session,
    report_id: uuid.UUID,
    *,
    storage: StorageBackend | None = None,
    settings: Settings | None = None,
) -> list[DuplicateMatch]:
    """Detect candidate duplicates for a report and idempotently store pending matches."""
    resolved_settings = settings or get_settings()
    resolved_storage = storage or get_local_storage(resolved_settings)

    report = db.scalar(
        select(HazardReport)
        .options(joinedload(HazardReport.images))
        .where(HazardReport.id == report_id)
    )
    if (
        report is None
        or report.deleted_at is not None
        or report.status in ("rejected", "resolved")
        or report.duplicate_of_id is not None
    ):
        return []

    _backfill_missing_hashes(db, list(report.images), resolved_storage)

    window_delta = timedelta(days=resolved_settings.DUPLICATE_WINDOW_DAYS)
    min_created = report.created_at - window_delta
    max_created = report.created_at + window_delta

    distance_expr = func.ST_Distance(HazardReport.location, report.location)
    candidate_rows = db.execute(
        select(HazardReport, distance_expr.label("distance_m"))
        .options(joinedload(HazardReport.images))
        .where(
            HazardReport.id != report.id,
            HazardReport.deleted_at.is_(None),
            HazardReport.status.notin_(("rejected", "resolved")),
            HazardReport.duplicate_of_id.is_(None),
            HazardReport.created_at >= min_created,
            HazardReport.created_at <= max_created,
            func.ST_DWithin(
                HazardReport.location,
                report.location,
                resolved_settings.DUPLICATE_RADIUS_M,
            ),
        )
        .order_by(distance_expr.asc(), HazardReport.created_at.asc())
    ).unique().all()

    if not candidate_rows:
        return []

    existing_rows = db.scalars(
        select(DuplicateMatch).where(
            or_(
                DuplicateMatch.report_id == report.id,
                DuplicateMatch.candidate_id == report.id,
            )
        )
    ).all()
    existing_by_pair: dict[frozenset[uuid.UUID], DuplicateMatch] = {
        frozenset((row.report_id, row.candidate_id)): row for row in existing_rows
    }

    stored_or_updated: list[DuplicateMatch] = []
    for candidate, dist_m in candidate_rows:
        pair_key = frozenset((report.id, candidate.id))
        existing = existing_by_pair.get(pair_key)
        if existing is not None and existing.decision in ("confirmed", "dismissed"):
            stored_or_updated.append(existing)
            continue

        _backfill_missing_hashes(db, list(candidate.images), resolved_storage)
        total_score, image_score, factors = compute_duplicate_score(
            report=report,
            candidate=candidate,
            distance_m=float(dist_m),
            settings=resolved_settings,
        )
        if total_score < float(resolved_settings.DUPLICATE_THRESHOLD):
            continue

        dec_total = Decimal(str(round(total_score, 4)))
        dec_img = Decimal(str(round(image_score, 4))) if image_score is not None else None

        if existing is not None:
            existing.distance_m = float(dist_m)
            existing.image_score = dec_img
            existing.total_score = dec_total
            existing.factors = factors
            stored_or_updated.append(existing)
        else:
            match = DuplicateMatch(
                report_id=report.id,
                candidate_id=candidate.id,
                image_score=dec_img,
                distance_m=float(dist_m),
                total_score=dec_total,
                factors=factors,
                decision="pending",
            )
            db.add(match)
            stored_or_updated.append(match)

    db.commit()
    return stored_or_updated


def detect_duplicates_hook(db: Session, report: HazardReport) -> None:
    """Post-analysis hook entrypoint for duplicate detection."""
    detect_duplicates_for_report(db, report.id)


def _factors_for_match(
    db: Session,
    match: DuplicateMatch,
    *,
    settings: Settings,
) -> DuplicateFactorsOut:
    """Return stored explainable factors, falling back to recomputation if absent."""
    if match.factors is not None:
        return DuplicateFactorsOut.model_validate(match.factors)

    rep_a = db.scalar(
        select(HazardReport)
        .options(joinedload(HazardReport.images))
        .where(HazardReport.id == match.report_id)
    )
    rep_b = db.scalar(
        select(HazardReport)
        .options(joinedload(HazardReport.images))
        .where(HazardReport.id == match.candidate_id)
    )
    if rep_a is not None and rep_b is not None:
        _, _, computed = compute_duplicate_score(
            report=rep_a,
            candidate=rep_b,
            distance_m=float(match.distance_m),
            settings=settings,
        )
        return DuplicateFactorsOut.model_validate(computed)

    radius_m = float(settings.DUPLICATE_RADIUS_M)
    return DuplicateFactorsOut(
        distance_m=float(match.distance_m),
        distance_score=max(0.0, min(1.0, 1.0 - float(match.distance_m) / radius_m)),
        image_score=float(match.image_score) if match.image_score is not None else None,
        min_hamming_distance=None,
        category_score=0.0,
        age_gap_days=0.0,
        time_score=0.0,
        exact_copy=False,
        rescaled=match.image_score is None,
        weights_used={},
    )


def _to_match_out(
    db: Session,
    match: DuplicateMatch,
    *,
    settings: Settings,
) -> DuplicateMatchOut:
    return DuplicateMatchOut(
        id=match.id,
        report_id=match.report_id,
        candidate_id=match.candidate_id,
        distance_m=float(match.distance_m),
        image_score=match.image_score,
        total_score=match.total_score,
        factors=_factors_for_match(db, match, settings=settings),
        decision=match.decision,
        reviewed_by=match.reviewed_by,
        reviewed_at=match.reviewed_at,
        created_at=match.created_at,
        updated_at=match.updated_at,
    )


def list_duplicate_matches(
    db: Session,
    *,
    decision: str | None = "pending",
    page: int = 1,
    page_size: int = 20,
    settings: Settings | None = None,
) -> PaginatedResponse[DuplicateMatchOut]:
    """List candidate duplicate matches optionally filtered by decision (admin)."""
    resolved_settings = settings or get_settings()
    conditions = []
    if decision is not None and decision.strip():
        conditions.append(DuplicateMatch.decision == decision.strip().lower())

    total = int(db.scalar(select(func.count(DuplicateMatch.id)).where(*conditions)) or 0)
    rows = db.scalars(
        select(DuplicateMatch)
        .where(*conditions)
        .order_by(DuplicateMatch.total_score.desc(), DuplicateMatch.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    return PaginatedResponse(
        items=[_to_match_out(db, row, settings=resolved_settings) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


def _load_report_summary(
    db: Session,
    report_id: uuid.UUID,
    *,
    api_prefix: str,
) -> DuplicateReportSummaryOut:
    row = db.execute(
        select(
            HazardReport,
            func.ST_Y(cast(HazardReport.location, Geometry)).label("latitude"),
            func.ST_X(cast(HazardReport.location, Geometry)).label("longitude"),
        )
        .options(joinedload(HazardReport.category), joinedload(HazardReport.images))
        .where(HazardReport.id == report_id, HazardReport.deleted_at.is_(None))
    ).unique().first()
    if row is None:
        raise NotFoundError("Hazard report not found.")
    report, lat, lng = row
    return _serialize_report_summary(
        report,
        latitude=float(lat),
        longitude=float(lng),
        api_prefix=api_prefix,
    )


def get_report_duplicates(
    db: Session,
    *,
    report_id: uuid.UUID,
    settings: Settings | None = None,
) -> ReportDuplicatesOut:
    """Return a hazard report and side-by-side summaries for all its duplicate candidates."""
    resolved_settings = settings or get_settings()
    target_summary = _load_report_summary(
        db,
        report_id,
        api_prefix=resolved_settings.API_V1_PREFIX,
    )

    matches = db.scalars(
        select(DuplicateMatch)
        .where(
            or_(
                DuplicateMatch.report_id == report_id,
                DuplicateMatch.candidate_id == report_id,
            )
        )
        .order_by(DuplicateMatch.total_score.desc(), DuplicateMatch.created_at.desc())
    ).all()

    pairs: list[ReportDuplicatePairOut] = []
    for match in matches:
        other_id = match.candidate_id if match.report_id == report_id else match.report_id
        other_row = db.execute(
            select(
                HazardReport,
                func.ST_Y(cast(HazardReport.location, Geometry)).label("latitude"),
                func.ST_X(cast(HazardReport.location, Geometry)).label("longitude"),
            )
            .options(joinedload(HazardReport.category), joinedload(HazardReport.images))
            .where(HazardReport.id == other_id, HazardReport.deleted_at.is_(None))
        ).unique().first()
        if other_row is None:
            continue
        other_rep, lat, lng = other_row
        pairs.append(
            ReportDuplicatePairOut(
                match=_to_match_out(db, match, settings=resolved_settings),
                other_report=_serialize_report_summary(
                    other_rep,
                    latitude=float(lat),
                    longitude=float(lng),
                    api_prefix=resolved_settings.API_V1_PREFIX,
                ),
            )
        )

    return ReportDuplicatesOut(report=target_summary, matches=pairs)


def _resolve_root_report(db: Session, report: HazardReport) -> HazardReport:
    """Follow duplicate_of_id to the root primary report while guarding against cycles."""
    current = report
    seen: set[uuid.UUID] = {current.id}
    while current.duplicate_of_id is not None:
        if current.duplicate_of_id in seen:
            raise ConflictError("Duplicate link cycle detected.", code="DUPLICATE_CYCLE")
        seen.add(current.duplicate_of_id)
        parent = db.scalar(
            select(HazardReport)
            .where(HazardReport.id == current.duplicate_of_id, HazardReport.deleted_at.is_(None))
            .with_for_update()
        )
        if parent is None:
            raise ConflictError(
                "Referenced primary report no longer exists.",
                code="INVALID_DUPLICATE_LINK",
            )
        current = parent
    return current


def decide_duplicate_match(
    db: Session,
    *,
    match_id: uuid.UUID,
    decision: str,
    admin: User,
    settings: Settings | None = None,
) -> DuplicateDecisionOut:
    """Confirm or dismiss a duplicate candidate match with cycle/chain prevention and audit."""
    resolved_settings = settings or get_settings()
    match = db.scalar(
        select(DuplicateMatch).where(DuplicateMatch.id == match_id).with_for_update()
    )
    if match is None:
        raise NotFoundError("Duplicate match not found.")

    now = datetime.now(UTC)

    if decision == "dismissed":
        if match.decision == "confirmed":
            raise ConflictError(
                "Use DELETE /reports/{id}/duplicate-link to unlink a confirmed duplicate.",
                code="DUPLICATE_ALREADY_CONFIRMED",
            )
        match.decision = "dismissed"
        match.reviewed_by = admin.id
        match.reviewed_at = now
        record_audit_log(
            db,
            actor_id=admin.id,
            action="duplicate.dismissed",
            entity_type="duplicate_match",
            entity_id=match.id,
            details={
                "report_id": str(match.report_id),
                "candidate_id": str(match.candidate_id),
            },
        )
        db.commit()
        db.refresh(match)
        return DuplicateDecisionOut(match=_to_match_out(db, match, settings=resolved_settings))

    # decision == "confirmed"
    ordered_ids = sorted([match.report_id, match.candidate_id])
    locked = db.scalars(
        select(HazardReport)
        .where(
            HazardReport.id.in_(ordered_ids),
            HazardReport.deleted_at.is_(None),
        )
        .order_by(HazardReport.id.asc())
        .with_for_update()
    ).all()
    if len(locked) != 2:
        raise NotFoundError("One or both reports in this duplicate match were not found.")

    by_id = {r.id: r for r in locked}
    root_a = _resolve_root_report(db, by_id[match.report_id])
    root_b = _resolve_root_report(db, by_id[match.candidate_id])

    if root_a.id == root_b.id:
        if match.decision == "confirmed":
            other_rep = (
                by_id[match.report_id]
                if by_id[match.report_id].id != root_a.id
                else by_id[match.candidate_id]
            )
            return DuplicateDecisionOut(
                match=_to_match_out(db, match, settings=resolved_settings),
                primary_report_id=root_a.id,
                duplicate_report_id=other_rep.id,
            )
        raise ConflictError(
            "Reports already belong to the same primary duplicate group.",
            code="DUPLICATE_CYCLE",
        )

    primary_root, secondary_root = sorted(
        (root_a, root_b),
        key=lambda rep: (rep.created_at, rep.id),
    )

    has_active_assignment = db.scalar(
        select(AuthorityAssignment.id).where(
            AuthorityAssignment.report_id == secondary_root.id,
            AuthorityAssignment.is_active.is_(True),
        )
    )
    if secondary_root.status in ("assigned", "in_progress") or has_active_assignment is not None:
        raise ConflictError(
            "Actively assigned reports cannot be linked as duplicates.",
            code="DUPLICATE_ASSIGNMENT_BLOCKED",
        )

    secondary_root.duplicate_of_id = primary_root.id
    # Flatten any direct children pointing to secondary_root so no duplicate chains exist.
    db.execute(
        update(HazardReport)
        .where(HazardReport.duplicate_of_id == secondary_root.id)
        .values(duplicate_of_id=primary_root.id)
    )

    match.decision = "confirmed"
    match.reviewed_by = admin.id
    match.reviewed_at = now
    record_audit_log(
        db,
        actor_id=admin.id,
        action="duplicate.confirmed",
        entity_type="duplicate_match",
        entity_id=match.id,
        details={
            "primary_report_id": str(primary_root.id),
            "duplicate_report_id": str(secondary_root.id),
        },
    )

    from app.services.notification_service import notify_duplicate_linked

    notify_duplicate_linked(
        db,
        duplicate_owner_id=secondary_root.user_id,
        duplicate_report_id=secondary_root.id,
        primary_report_id=primary_root.id,
    )
    db.commit()
    db.refresh(match)

    return DuplicateDecisionOut(
        match=_to_match_out(db, match, settings=resolved_settings),
        primary_report_id=primary_root.id,
        duplicate_report_id=secondary_root.id,
    )


def unlink_duplicate_report(
    db: Session,
    *,
    report_id: uuid.UUID,
    admin: User,
) -> DuplicateLinkDeleteOut:
    """Remove duplicate_of_id link from a report, mark confirmed match dismissed, and audit."""
    report = db.scalar(
        select(HazardReport)
        .where(HazardReport.id == report_id, HazardReport.deleted_at.is_(None))
        .with_for_update()
    )
    if report is None:
        raise NotFoundError("Hazard report not found.")
    if report.duplicate_of_id is None:
        raise ConflictError(
            "Report is not currently linked as a duplicate.",
            code="NOT_LINKED_DUPLICATE",
        )

    previous_primary = report.duplicate_of_id
    report.duplicate_of_id = None

    now = datetime.now(UTC)
    confirmed_rows = db.scalars(
        select(DuplicateMatch).where(
            DuplicateMatch.decision == "confirmed",
            or_(
                and_(
                    DuplicateMatch.report_id == report.id,
                    DuplicateMatch.candidate_id == previous_primary,
                ),
                and_(
                    DuplicateMatch.report_id == previous_primary,
                    DuplicateMatch.candidate_id == report.id,
                ),
            ),
        )
    ).all()
    for match in confirmed_rows:
        match.decision = "dismissed"
        match.reviewed_by = admin.id
        match.reviewed_at = now

    record_audit_log(
        db,
        actor_id=admin.id,
        action="report.duplicate_unlinked",
        entity_type="hazard_report",
        entity_id=report.id,
        details={"previous_duplicate_of_id": str(previous_primary)},
    )
    db.commit()

    return DuplicateLinkDeleteOut(
        report_id=report.id,
        previous_duplicate_of_id=previous_primary,
        duplicate_of_id=None,
    )
