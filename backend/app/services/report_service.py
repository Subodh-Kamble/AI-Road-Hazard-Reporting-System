"""Business logic for hazard report submission, retrieval, editing, soft delete, and media."""

import math
import uuid
from datetime import UTC, datetime, timedelta
from typing import BinaryIO

from fastapi import UploadFile
from geoalchemy2 import Geometry, WKTElement
from sqlalchemy import cast, func, select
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
from app.models.hazard import HazardCategory, HazardReport, ReportImage
from app.models.workflow import AuthorityAssignment, ReportStatusHistory
from app.schemas.common import PaginatedResponse
from app.schemas.report import (
    CategoryBrief,
    ReportImageOut,
    ReportOut,
    ReportStatusHistoryOut,
    ReportUpdateRequest,
)
from app.services.image_service import cleanup_stored_image, save_uploaded_image
from app.services.status_service import VALID_STATUSES
from app.storage.base import StorageBackend
from app.storage.local import get_local_storage

_VALID_LOCATION_SOURCES = frozenset({"gps", "manual"})


def _validate_coordinates(latitude: float, longitude: float) -> None:
    if not math.isfinite(latitude) or latitude < -90.0 or latitude > 90.0:
        raise ValidationError("Latitude must be between -90 and 90 degrees.")
    if not math.isfinite(longitude) or longitude < -180.0 or longitude > 180.0:
        raise ValidationError("Longitude must be between -180 and 180 degrees.")


def _validate_active_category(db: Session, category_id: int) -> HazardCategory:
    category = db.scalar(select(HazardCategory).where(HazardCategory.id == category_id))
    if category is None:
        raise NotFoundError("Hazard category not found.")
    if not category.is_active:
        raise ValidationError("Selected hazard category is not active.")
    return category


def _is_assigned_authority(db: Session, *, report_id: uuid.UUID, user: User) -> bool:
    if user.role is None or user.role.name != "authority":
        return False
    assignment = db.scalar(
        select(AuthorityAssignment).where(
            AuthorityAssignment.report_id == report_id,
            AuthorityAssignment.is_active.is_(True),
        )
    )
    if assignment is None:
        return False
    if assignment.assignee_id is not None:
        return assignment.assignee_id == user.id
    return user.department_id is not None and user.department_id == assignment.department_id


def _assert_can_view_report(db: Session, report: HazardReport, viewer: User) -> bool:
    """Enforce report visibility rules and return whether viewer is privileged to see identity."""
    role_name = viewer.role.name if viewer.role else ""
    if role_name == "admin":
        return True

    if report.deleted_at is not None:
        raise NotFoundError("Hazard report not found.")

    if report.user_id == viewer.id:
        return True

    if role_name == "authority":
        if _is_assigned_authority(db, report_id=report.id, user=viewer):
            return True
        raise ForbiddenError("You do not have permission to view this report.")

    if report.status == "rejected":
        raise ForbiddenError("You do not have permission to view this report.")

    return False


def _fetch_primary_statuses(
    db: Session,
    reports: list[HazardReport],
) -> dict[uuid.UUID, str]:
    """Load current status of primary reports referenced by duplicate_of_id."""
    primary_ids = {r.duplicate_of_id for r in reports if r.duplicate_of_id is not None}
    if not primary_ids:
        return {}
    rows = db.execute(
        select(HazardReport.id, HazardReport.status).where(
            HazardReport.id.in_(primary_ids),
            HazardReport.deleted_at.is_(None),
        )
    ).all()
    return {row.id: row.status for row in rows}


def _to_report_out(
    report: HazardReport,
    *,
    latitude: float,
    longitude: float,
    viewer_id: uuid.UUID,
    api_prefix: str = "/api/v1",
    primary_status: str | None = None,
) -> ReportOut:
    sorted_images = sorted(report.images, key=lambda img: (img.created_at, img.id))
    return ReportOut(
        id=report.id,
        category=CategoryBrief.model_validate(report.category),
        description=report.description,
        latitude=float(latitude),
        longitude=float(longitude),
        location_source=report.location_source,
        address_text=report.address_text,
        status=report.status,
        severity=report.severity,
        priority_score=report.priority_score,
        duplicate_of_id=report.duplicate_of_id,
        primary_status=primary_status,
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
        is_mine=(report.user_id == viewer_id),
    )


def _fetch_report_with_coords(
    db: Session,
    report_id: uuid.UUID,
) -> tuple[HazardReport, float, float]:
    row = db.execute(
        select(
            HazardReport,
            func.ST_Y(cast(HazardReport.location, Geometry)).label("latitude"),
            func.ST_X(cast(HazardReport.location, Geometry)).label("longitude"),
        )
        .options(joinedload(HazardReport.category), joinedload(HazardReport.images))
        .where(HazardReport.id == report_id)
    ).unique().first()
    if row is None:
        raise NotFoundError("Hazard report not found.")
    report, latitude, longitude = row
    return report, float(latitude), float(longitude)


def create_report(
    db: Session,
    *,
    current_user: User,
    category_id: int,
    description: str,
    latitude: float,
    longitude: float,
    location_source: str,
    location_accuracy_m: float | None,
    address_text: str | None,
    images: list[UploadFile],
    storage: StorageBackend | None = None,
    settings: Settings | None = None,
) -> ReportOut:
    """Validate inputs, store 1-3 images, and create report, images, and history atomically."""
    resolved_settings = settings or get_settings()
    resolved_storage = storage or get_local_storage(resolved_settings)

    cleaned_description = description.strip()
    if len(cleaned_description) < 10 or len(cleaned_description) > 2000:
        raise ValidationError("Description must be between 10 and 2000 characters.")

    _validate_coordinates(latitude, longitude)

    if location_source not in _VALID_LOCATION_SOURCES:
        raise ValidationError("location_source must be 'gps' or 'manual'.")

    if location_accuracy_m is not None and (
        not math.isfinite(location_accuracy_m) or location_accuracy_m < 0
    ):
        raise ValidationError("location_accuracy_m must be a non-negative number.")

    cleaned_address: str | None = None
    if address_text is not None:
        stripped_address = address_text.strip()
        if len(stripped_address) > 500:
            raise ValidationError("address_text must not exceed 500 characters.")
        cleaned_address = stripped_address or None

    if not images or len(images) > 3:
        raise ValidationError("Between 1 and 3 images are required.")

    _validate_active_category(db, category_id)

    cutoff = datetime.now(UTC) - timedelta(hours=24)
    recent_submissions = int(
        db.scalar(
            select(func.count(HazardReport.id)).where(
                HazardReport.user_id == current_user.id,
                HazardReport.created_at >= cutoff,
            )
        )
        or 0
    )
    if recent_submissions >= resolved_settings.REPORT_SUBMISSIONS_PER_24H:
        raise RateLimitError("Daily report submission limit reached. Please try again later.")

    stored_keys: list[str] = []
    try:
        stored_metadata = []
        for upload in images:
            meta = save_uploaded_image(
                upload,
                storage=resolved_storage,
                settings=resolved_settings,
            )
            stored_keys.append(meta.storage_key)
            stored_metadata.append(meta)

        report = HazardReport(
            user_id=current_user.id,
            category_id=category_id,
            description=cleaned_description,
            # PostGIS expects POINT(longitude latitude)
            location=WKTElement(f"POINT({longitude} {latitude})", srid=4326),
            location_source=location_source,
            location_accuracy_m=location_accuracy_m,
            address_text=cleaned_address,
        )
        db.add(report)
        db.flush()

        for meta in stored_metadata:
            db.add(
                ReportImage(
                    report_id=report.id,
                    storage_key=meta.storage_key,
                    mime_type=meta.mime_type,
                    size_bytes=meta.size_bytes,
                    width=meta.width,
                    height=meta.height,
                    sha256=meta.sha256,
                    phash=meta.phash,
                )
            )

        db.add(
            ReportStatusHistory(
                report_id=report.id,
                from_status=None,
                to_status="submitted",
                changed_by=current_user.id,
                remarks="Report submitted.",
                created_at=datetime.now(UTC),
            )
        )
        db.commit()
    except Exception:
        db.rollback()
        for key in stored_keys:
            cleanup_stored_image(resolved_storage, key)
        raise

    created, lat, lon = _fetch_report_with_coords(db, report.id)
    primary_map = _fetch_primary_statuses(db, [created])
    return _to_report_out(
        created,
        latitude=lat,
        longitude=lon,
        viewer_id=current_user.id,
        api_prefix=resolved_settings.API_V1_PREFIX,
        primary_status=(
            primary_map.get(created.duplicate_of_id) if created.duplicate_of_id else None
        ),
    )


def list_my_reports(
    db: Session,
    *,
    current_user: User,
    status_filter: str | None = None,
    category_id: int | None = None,
    page: int = 1,
    page_size: int = 20,
    api_prefix: str = "/api/v1",
) -> PaginatedResponse[ReportOut]:
    """List non-deleted reports created by the signed-in user."""
    conditions = [
        HazardReport.user_id == current_user.id,
        HazardReport.deleted_at.is_(None),
    ]
    if status_filter is not None and status_filter.strip():
        normalized = status_filter.strip().lower()
        if normalized not in VALID_STATUSES:
            raise ValidationError("Invalid status filter.")
        conditions.append(HazardReport.status == normalized)
    if category_id is not None:
        conditions.append(HazardReport.category_id == category_id)

    total = int(db.scalar(select(func.count(HazardReport.id)).where(*conditions)) or 0)

    rows = db.execute(
        select(
            HazardReport,
            func.ST_Y(cast(HazardReport.location, Geometry)).label("latitude"),
            func.ST_X(cast(HazardReport.location, Geometry)).label("longitude"),
        )
        .options(joinedload(HazardReport.category), joinedload(HazardReport.images))
        .where(*conditions)
        .order_by(HazardReport.created_at.desc(), HazardReport.id.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).unique().all()
    primary_map = _fetch_primary_statuses(db, [report for report, _, _ in rows])

    return PaginatedResponse(
        items=[
            _to_report_out(
                report,
                latitude=float(lat),
                longitude=float(lon),
                viewer_id=current_user.id,
                api_prefix=api_prefix,
                primary_status=(
                    primary_map.get(report.duplicate_of_id) if report.duplicate_of_id else None
                ),
            )
            for report, lat, lon in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


def get_report(
    db: Session,
    *,
    report_id: uuid.UUID,
    viewer: User,
    api_prefix: str = "/api/v1",
) -> ReportOut:
    """Fetch a single hazard report subject to role and status visibility rules."""
    report, lat, lon = _fetch_report_with_coords(db, report_id)
    _assert_can_view_report(db, report, viewer)
    primary_map = _fetch_primary_statuses(db, [report])
    return _to_report_out(
        report,
        latitude=lat,
        longitude=lon,
        viewer_id=viewer.id,
        api_prefix=api_prefix,
        primary_status=(
            primary_map.get(report.duplicate_of_id) if report.duplicate_of_id else None
        ),
    )


def update_own_report(
    db: Session,
    *,
    report_id: uuid.UUID,
    current_user: User,
    payload: ReportUpdateRequest,
    api_prefix: str = "/api/v1",
) -> ReportOut:
    """Allow report owner to edit description, category, or address_text only while submitted."""
    report = db.scalar(
        select(HazardReport).where(
            HazardReport.id == report_id,
            HazardReport.deleted_at.is_(None),
        )
    )
    if report is None:
        raise NotFoundError("Hazard report not found.")

    if report.user_id != current_user.id:
        raise ForbiddenError("Only the report owner can edit this report.")

    if report.status != "submitted":
        raise ConflictError(
            "Report can only be edited while its status is 'submitted'.",
            code="REPORT_EDIT_LOCKED",
        )

    fields = payload.model_fields_set
    category_changed = False
    if "description" in fields:
        if payload.description is None:
            raise ValidationError("description cannot be null.")
        report.description = payload.description
    if "category_id" in fields:
        if payload.category_id is None:
            raise ValidationError("category_id cannot be null.")
        _validate_active_category(db, payload.category_id)
        if report.category_id != payload.category_id:
            category_changed = True
        report.category_id = payload.category_id
    if "address_text" in fields:
        report.address_text = payload.address_text

    db.commit()
    if category_changed:
        from app.services.severity_service import recalculate_priority

        recalculate_priority(db, report.id, commit=True)
    updated, lat, lon = _fetch_report_with_coords(db, report.id)
    primary_map = _fetch_primary_statuses(db, [updated])
    return _to_report_out(
        updated,
        latitude=lat,
        longitude=lon,
        viewer_id=current_user.id,
        api_prefix=api_prefix,
        primary_status=(
            primary_map.get(updated.duplicate_of_id) if updated.duplicate_of_id else None
        ),
    )


def delete_own_report(
    db: Session,
    *,
    report_id: uuid.UUID,
    current_user: User,
) -> None:
    """Soft-delete a report owned by current_user while its status is 'submitted'."""
    report = db.scalar(
        select(HazardReport).where(
            HazardReport.id == report_id,
            HazardReport.deleted_at.is_(None),
        )
    )
    if report is None:
        raise NotFoundError("Hazard report not found.")

    if report.user_id != current_user.id:
        raise ForbiddenError("Only the report owner can delete this report.")

    if report.status != "submitted":
        raise ConflictError(
            "Report can only be deleted while its status is 'submitted'.",
            code="REPORT_DELETE_LOCKED",
        )

    report.deleted_at = datetime.now(UTC)
    db.commit()


def get_report_history(
    db: Session,
    *,
    report_id: uuid.UUID,
    viewer: User,
) -> list[ReportStatusHistoryOut]:
    """Return chronological status history subject to report visibility rules."""
    report = db.scalar(select(HazardReport).where(HazardReport.id == report_id))
    if report is None:
        raise NotFoundError("Hazard report not found.")
    expose_identity = _assert_can_view_report(db, report, viewer)

    rows = db.scalars(
        select(ReportStatusHistory)
        .where(ReportStatusHistory.report_id == report_id)
        .order_by(ReportStatusHistory.created_at.asc(), ReportStatusHistory.id.asc())
    ).all()

    return [
        ReportStatusHistoryOut(
            id=row.id,
            from_status=row.from_status,
            to_status=row.to_status,
            changed_by=row.changed_by if expose_identity else None,
            remarks=row.remarks,
            created_at=row.created_at,
        )
        for row in rows
    ]


def open_report_image_stream(
    db: Session,
    *,
    report_id: uuid.UUID,
    image_id: uuid.UUID,
    viewer: User,
    storage: StorageBackend | None = None,
    settings: Settings | None = None,
) -> tuple[ReportImage, BinaryIO]:
    """Authorize viewer for the parent report and open the stored image binary stream."""
    resolved_settings = settings or get_settings()
    resolved_storage = storage or get_local_storage(resolved_settings)

    report = db.scalar(select(HazardReport).where(HazardReport.id == report_id))
    if report is None:
        raise NotFoundError("Hazard report not found.")
    _assert_can_view_report(db, report, viewer)

    image = db.scalar(
        select(ReportImage).where(
            ReportImage.id == image_id,
            ReportImage.report_id == report_id,
        )
    )
    if image is None:
        raise NotFoundError("Report image not found.")

    return image, resolved_storage.open(image.storage_key)
