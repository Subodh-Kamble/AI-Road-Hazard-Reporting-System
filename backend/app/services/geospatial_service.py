"""PostGIS geospatial queries (nearby search, bbox map markers) and location risk updates."""

import math
import uuid
from decimal import Decimal

from geoalchemy2 import Geography, Geometry, WKTElement
from sqlalchemy import and_, cast, exists, func, or_, select
from sqlalchemy.orm import Session, joinedload
from sqlalchemy.sql.elements import ColumnElement

from app.core.exceptions import NotFoundError, ValidationError
from app.models.auth import User
from app.models.hazard import HazardCategory, HazardReport
from app.models.workflow import AuthorityAssignment
from app.schemas.common import PaginatedResponse
from app.schemas.geo import (
    LocationRiskOut,
    MapMarkerOut,
    MapMarkersResponse,
    NearbyReportOut,
)
from app.services.audit_service import record_audit_log
from app.services.report_service import _to_report_out, _validate_coordinates
from app.services.status_service import VALID_STATUSES

VALID_SEVERITIES: frozenset[str] = frozenset({"critical", "high", "medium", "low"})
DEFAULT_NEARBY_RADIUS_M = 1000.0
MAX_NEARBY_RADIUS_M = 10000.0
MAX_MAP_MARKERS = 500
_BBOX_TILE_DEGREES = 90.0
_BBOX_SEGMENT_DEGREES = 2.0


def parse_bbox(bbox: str) -> tuple[float, float, float, float]:
    """Parse and validate `minLng,minLat,maxLng,maxLat` bounding box coordinates."""
    parts = [part.strip() for part in bbox.split(",")]
    if len(parts) != 4:
        raise ValidationError(
            "bbox must contain 4 comma-separated numbers: minLng,minLat,maxLng,maxLat."
        )

    try:
        min_lng, min_lat, max_lng, max_lat = (float(part) for part in parts)
    except ValueError as exc:
        raise ValidationError("bbox coordinates must be valid numbers.") from exc

    if not all(math.isfinite(val) for val in (min_lng, min_lat, max_lng, max_lat)):
        raise ValidationError("bbox coordinates must be finite numbers.")

    if min_lng < -180.0 or min_lng > 180.0 or max_lng < -180.0 or max_lng > 180.0:
        raise ValidationError("bbox longitude values must be between -180 and 180 degrees.")
    if min_lat < -90.0 or min_lat > 90.0 or max_lat < -90.0 or max_lat > 90.0:
        raise ValidationError("bbox latitude values must be between -90 and 90 degrees.")
    if min_lng >= max_lng:
        raise ValidationError("bbox minLng must be strictly less than maxLng.")
    if min_lat >= max_lat:
        raise ValidationError("bbox minLat must be strictly less than maxLat.")

    return min_lng, min_lat, max_lng, max_lat


def validate_radius_m(radius_m: float) -> float:
    """Validate search radius in meters within `(0, 10000]`."""
    if not math.isfinite(radius_m) or radius_m <= 0.0 or radius_m > MAX_NEARBY_RADIUS_M:
        raise ValidationError(
            f"radius_m must be greater than 0 and at most {int(MAX_NEARBY_RADIUS_M)}."
        )
    return float(radius_m)


def build_geography_point(latitude: float, longitude: float) -> WKTElement:
    """Construct a PostGIS SRID 4326 WKTElement with longitude first."""
    _validate_coordinates(latitude, longitude)
    return WKTElement(f"POINT({longitude} {latitude})", srid=4326)


def _split_axis_range(start: float, end: float, max_span: float) -> list[tuple[float, float]]:
    """Split `[start, end]` into sub-intervals of at most `max_span` degrees."""
    slices: list[tuple[float, float]] = []
    cursor = start
    while cursor < end:
        nxt = min(end, cursor + max_span)
        slices.append((cursor, nxt))
        cursor = nxt
    return slices


def build_bbox_geography_filter(
    min_lng: float,
    min_lat: float,
    max_lng: float,
    max_lat: float,
) -> ColumnElement[bool]:
    """Build a spatial-index-friendly geography bounding-box filter.

    Boxes are tiled to <=90 degrees so PostGIS spheroidal geography polygons never
    invert or fail on antipodal edges while keeping `HazardReport.location` uncast
    so `ix_hazard_reports_location` GiST index is used.
    """
    lng_slices = _split_axis_range(min_lng, max_lng, _BBOX_TILE_DEGREES)
    lat_slices = _split_axis_range(min_lat, max_lat, _BBOX_TILE_DEGREES)

    predicates = [
        func.ST_Intersects(
            HazardReport.location,
            cast(
                func.ST_Segmentize(
                    func.ST_MakeEnvelope(x0, y0, x1, y1, 4326),
                    _BBOX_SEGMENT_DEGREES,
                ),
                Geography,
            ),
        )
        for x0, x1 in lng_slices
        for y0, y1 in lat_slices
    ]
    if len(predicates) == 1:
        return predicates[0]
    return or_(*predicates)


def _visibility_conditions(viewer: User) -> list[ColumnElement[bool]]:
    """Return SQL visibility filters matching citizen, assigned authority, and admin roles."""
    conditions: list[ColumnElement[bool]] = [HazardReport.deleted_at.is_(None)]
    role_name = viewer.role.name if viewer.role else ""

    if role_name == "admin":
        return conditions

    if role_name == "authority":
        assignee_match = (
            AuthorityAssignment.assignee_id == viewer.id
            if viewer.department_id is None
            else or_(
                AuthorityAssignment.assignee_id == viewer.id,
                and_(
                    AuthorityAssignment.assignee_id.is_(None),
                    AuthorityAssignment.department_id == viewer.department_id,
                ),
            )
        )
        conditions.append(
            exists(
                select(AuthorityAssignment.id).where(
                    AuthorityAssignment.report_id == HazardReport.id,
                    AuthorityAssignment.is_active.is_(True),
                    assignee_match,
                )
            )
        )
        return conditions

    # Citizens never see soft-deleted or rejected reports in geospatial views.
    conditions.append(HazardReport.status != "rejected")
    return conditions


def _filter_conditions(
    *,
    category: str | None,
    status: str | None,
    severity: str | None,
) -> list[ColumnElement[bool]]:
    """Validate and translate optional category, status, and severity query filters."""
    conditions: list[ColumnElement[bool]] = []

    if category is not None and category.strip():
        cleaned_cat = category.strip()
        if cleaned_cat.lstrip("+-").isdigit():
            cat_id = int(cleaned_cat)
            if cat_id < 1:
                raise ValidationError("Category ID filter must be a positive integer.")
            conditions.append(HazardReport.category_id == cat_id)
        else:
            conditions.append(func.lower(HazardCategory.code) == cleaned_cat.lower())

    if status is not None and status.strip():
        normalized_status = status.strip().lower()
        if normalized_status not in VALID_STATUSES:
            raise ValidationError("Invalid status filter.")
        conditions.append(HazardReport.status == normalized_status)

    if severity is not None and severity.strip():
        normalized_severity = severity.strip().lower()
        if normalized_severity not in VALID_SEVERITIES:
            raise ValidationError("Invalid severity filter.")
        conditions.append(HazardReport.severity == normalized_severity)

    return conditions


def find_nearby_reports(
    db: Session,
    *,
    viewer: User,
    latitude: float,
    longitude: float,
    radius_m: float = DEFAULT_NEARBY_RADIUS_M,
    category: str | None = None,
    status: str | None = None,
    severity: str | None = None,
    page: int = 1,
    page_size: int = 20,
    api_prefix: str = "/api/v1",
) -> PaginatedResponse[NearbyReportOut]:
    """Return paginated hazard reports within `radius_m` ordered nearest first."""
    resolved_radius = validate_radius_m(radius_m)
    origin = build_geography_point(latitude, longitude)

    conditions = [
        func.ST_DWithin(HazardReport.location, origin, resolved_radius),
        *_visibility_conditions(viewer),
        *_filter_conditions(category=category, status=status, severity=severity),
    ]

    total = int(
        db.scalar(
            select(func.count(HazardReport.id))
            .join(HazardCategory, HazardReport.category_id == HazardCategory.id)
            .where(*conditions)
        )
        or 0
    )

    distance_expr = func.ST_Distance(HazardReport.location, origin)
    stmt = (
        select(
            HazardReport,
            func.ST_Y(cast(HazardReport.location, Geometry)).label("latitude"),
            func.ST_X(cast(HazardReport.location, Geometry)).label("longitude"),
            distance_expr.label("distance_m"),
        )
        .join(HazardCategory, HazardReport.category_id == HazardCategory.id)
        .options(joinedload(HazardReport.category), joinedload(HazardReport.images))
        .where(*conditions)
        .order_by(distance_expr.asc(), HazardReport.created_at.desc(), HazardReport.id.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    rows = db.execute(stmt).unique().all()

    items = []
    for report, lat, lng, dist in rows:
        base_out = _to_report_out(
            report,
            latitude=float(lat),
            longitude=float(lng),
            viewer_id=viewer.id,
            api_prefix=api_prefix,
        )
        items.append(
            NearbyReportOut(
                **base_out.model_dump(),
                distance_m=round(float(dist), 2),
            )
        )

    return PaginatedResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
    )


def get_map_markers(
    db: Session,
    *,
    viewer: User,
    bbox: str,
    category: str | None = None,
    status: str | None = None,
    severity: str | None = None,
) -> MapMarkersResponse:
    """Return up to 500 lightweight map markers within `bbox` using the spatial index."""
    min_lng, min_lat, max_lng, max_lat = parse_bbox(bbox)
    conditions = [
        build_bbox_geography_filter(min_lng, min_lat, max_lng, max_lat),
        *_visibility_conditions(viewer),
        *_filter_conditions(category=category, status=status, severity=severity),
    ]

    stmt = (
        select(
            HazardReport.id,
            func.ST_Y(cast(HazardReport.location, Geometry)).label("lat"),
            func.ST_X(cast(HazardReport.location, Geometry)).label("lng"),
            HazardCategory.code.label("category_code"),
            HazardReport.status,
            HazardReport.severity,
        )
        .join(HazardCategory, HazardReport.category_id == HazardCategory.id)
        .where(*conditions)
        .order_by(HazardReport.created_at.desc(), HazardReport.id.asc())
        .limit(MAX_MAP_MARKERS + 1)
    )
    rows = db.execute(stmt).all()

    truncated = len(rows) > MAX_MAP_MARKERS
    visible_rows = rows[:MAX_MAP_MARKERS]

    return MapMarkersResponse(
        markers=[
            MapMarkerOut(
                id=row.id,
                lat=float(row.lat),
                lng=float(row.lng),
                category_code=row.category_code,
                status=row.status,
                severity=row.severity,
            )
            for row in visible_rows
        ],
        truncated=truncated,
    )


def update_report_location_risk(
    db: Session,
    *,
    report_id: uuid.UUID,
    admin: User,
    location_risk: Decimal,
    reason: str,
) -> LocationRiskOut:
    """Update a report's location_risk (0..1) and record an atomic admin audit log."""
    report = db.scalar(
        select(HazardReport).where(
            HazardReport.id == report_id,
            HazardReport.deleted_at.is_(None),
        )
    )
    if report is None:
        raise NotFoundError("Hazard report not found.")

    previous_risk = report.location_risk
    report.location_risk = location_risk
    db.flush()

    record_audit_log(
        db,
        actor_id=admin.id,
        action="report.location_risk_updated",
        entity_type="hazard_report",
        entity_id=report.id,
        details={
            "previous_location_risk": str(previous_risk),
            "new_location_risk": str(report.location_risk),
            "reason": reason,
        },
    )
    db.commit()

    from app.services.severity_service import recalculate_priority

    recalculate_priority(db, report.id, commit=True)
    db.refresh(report)

    return LocationRiskOut(
        report_id=report.id,
        location_risk=report.location_risk,
        reason=reason,
        updated_at=report.updated_at,
    )
