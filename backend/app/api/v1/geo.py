"""Geospatial search, map marker, and location risk API endpoints."""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.v1.deps import get_current_user, require_roles
from app.core.config import Settings, get_settings
from app.database.session import get_db
from app.models.auth import User
from app.schemas.common import PaginatedResponse
from app.schemas.geo import (
    LocationRiskOut,
    LocationRiskUpdateRequest,
    MapMarkersResponse,
    NearbyReportOut,
)
from app.services.geospatial_service import (
    DEFAULT_NEARBY_RADIUS_M,
    MAX_NEARBY_RADIUS_M,
    find_nearby_reports,
    get_map_markers,
    update_report_location_risk,
)

geo_router = APIRouter(prefix="/geo", tags=["geo"])
report_location_router = APIRouter(prefix="/reports", tags=["geo"])


@geo_router.get(
    "/nearby",
    response_model=PaginatedResponse[NearbyReportOut],
    summary="Find nearby road hazard reports ordered closest first",
)
def read_nearby_reports(
    lat: float = Query(
        ..., ge=-90.0, le=90.0, description="Center latitude in degrees (-90..90)"
    ),
    lng: float = Query(
        ..., ge=-180.0, le=180.0, description="Center longitude in degrees (-180..180)"
    ),
    radius_m: float = Query(
        default=DEFAULT_NEARBY_RADIUS_M,
        gt=0.0,
        le=MAX_NEARBY_RADIUS_M,
        description="Search radius in meters (default 1000, max 10000)",
    ),
    category: str | None = Query(default=None, description="Category ID or code filter"),
    status: str | None = Query(default=None, description="Report status filter"),
    severity: str | None = Query(default=None, description="Report severity filter"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PaginatedResponse[NearbyReportOut]:
    """Return paginated reports within radius_m sorted by nearest distance."""
    return find_nearby_reports(
        db,
        viewer=current_user,
        latitude=lat,
        longitude=lng,
        radius_m=radius_m,
        category=category,
        status=status,
        severity=severity,
        page=page,
        page_size=page_size,
        api_prefix=settings.API_V1_PREFIX,
    )


@geo_router.get(
    "/map",
    response_model=MapMarkersResponse,
    summary="Fetch up to 500 lightweight hazard markers inside a bounding box",
)
def read_map_markers(
    bbox: str = Query(..., description="Bounding box as minLng,minLat,maxLng,maxLat"),
    category: str | None = Query(default=None, description="Category ID or code filter"),
    status: str | None = Query(default=None, description="Report status filter"),
    severity: str | None = Query(default=None, description="Report severity filter"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MapMarkersResponse:
    """Return up to 500 map markers inside bbox plus a truncated flag."""
    return get_map_markers(
        db,
        viewer=current_user,
        bbox=bbox,
        category=category,
        status=status,
        severity=severity,
    )


@report_location_router.patch(
    "/{report_id}/location-risk",
    response_model=LocationRiskOut,
    summary="Update a hazard report's location risk weight (admin only)",
)
def patch_report_location_risk(
    report_id: uuid.UUID,
    payload: LocationRiskUpdateRequest,
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> LocationRiskOut:
    """Allow administrators to update location_risk (0..1) with an audit log entry."""
    return update_report_location_risk(
        db,
        report_id=report_id,
        admin=admin,
        location_risk=payload.location_risk,
        reason=payload.reason,
    )
