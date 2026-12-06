"""Thin analytics endpoints for admin insights and authority department metrics."""

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.v1.deps import require_roles
from app.database.session import get_db
from app.models.auth import User
from app.schemas.analytics import (
    AnalyticsOverviewOut,
    AuthoritiesAnalyticsOut,
    CategoryAnalyticsItemOut,
    LocationsAnalyticsOut,
    MyDepartmentAnalyticsOut,
    ResolutionAnalyticsOut,
    SeverityAnalyticsOut,
    TrendsAnalyticsOut,
)
from app.services.analytics_service import (
    get_authorities_analytics,
    get_categories_analytics,
    get_locations_analytics,
    get_my_department_analytics,
    get_overview_analytics,
    get_resolution_analytics,
    get_severity_analytics,
    get_trends_analytics,
)

router = APIRouter(prefix="/analytics", tags=["analytics"])


@router.get(
    "/overview",
    response_model=AnalyticsOverviewOut,
    summary="Overview hazard counts, statuses, pending, critical, and duplicates (admin only)",
)
def read_analytics_overview(
    from_date: str | None = Query(default=None, alias="from"),
    to_date: str | None = Query(default=None, alias="to"),
    category: str | None = Query(default=None),
    department: uuid.UUID | None = Query(default=None),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> AnalyticsOverviewOut:
    """Return aggregated overview metrics for administrators."""
    return get_overview_analytics(
        db,
        from_raw=from_date,
        to_raw=to_date,
        category=category,
        department_id=department,
    )


@router.get(
    "/categories",
    response_model=list[CategoryAnalyticsItemOut],
    summary="Hazard distribution by category (admin only)",
)
def read_analytics_categories(
    from_date: str | None = Query(default=None, alias="from"),
    to_date: str | None = Query(default=None, alias="to"),
    category: str | None = Query(default=None),
    department: uuid.UUID | None = Query(default=None),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[CategoryAnalyticsItemOut]:
    """Return report counts grouped by hazard category."""
    return get_categories_analytics(
        db,
        from_raw=from_date,
        to_raw=to_date,
        category=category,
        department_id=department,
    )


@router.get(
    "/severity",
    response_model=SeverityAnalyticsOut,
    summary="Hazard distribution by severity band (admin only)",
)
def read_analytics_severity(
    from_date: str | None = Query(default=None, alias="from"),
    to_date: str | None = Query(default=None, alias="to"),
    category: str | None = Query(default=None),
    department: uuid.UUID | None = Query(default=None),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> SeverityAnalyticsOut:
    """Return report counts grouped by severity classification."""
    return get_severity_analytics(
        db,
        from_raw=from_date,
        to_raw=to_date,
        category=category,
        department_id=department,
    )


@router.get(
    "/trends",
    response_model=TrendsAnalyticsOut,
    summary="Weekly or monthly hazard reporting trends in Asia/Kolkata (admin only)",
)
def read_analytics_trends(
    interval: Literal["week", "month"] = Query(default="week"),
    from_date: str | None = Query(default=None, alias="from"),
    to_date: str | None = Query(default=None, alias="to"),
    category: str | None = Query(default=None),
    department: uuid.UUID | None = Query(default=None),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> TrendsAnalyticsOut:
    """Return zero-filled time-series buckets grouped in Asia/Kolkata."""
    return get_trends_analytics(
        db,
        interval=interval,
        from_raw=from_date,
        to_raw=to_date,
        category=category,
        department_id=department,
    )


@router.get(
    "/locations",
    response_model=LocationsAnalyticsOut,
    summary="PostGIS grid cell hotspot statistics (admin only)",
)
def read_analytics_locations(
    cell_m: int = Query(default=500, ge=50, le=50000),
    from_date: str | None = Query(default=None, alias="from"),
    to_date: str | None = Query(default=None, alias="to"),
    category: str | None = Query(default=None),
    department: uuid.UUID | None = Query(default=None),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> LocationsAnalyticsOut:
    """Aggregate report counts into PostGIS metric grid cells."""
    return get_locations_analytics(
        db,
        cell_m=cell_m,
        from_raw=from_date,
        to_raw=to_date,
        category=category,
        department_id=department,
    )


@router.get(
    "/resolution",
    response_model=ResolutionAnalyticsOut,
    summary="Resolution latency metrics and open hazard age buckets (admin only)",
)
def read_analytics_resolution(
    from_date: str | None = Query(default=None, alias="from"),
    to_date: str | None = Query(default=None, alias="to"),
    category: str | None = Query(default=None),
    department: uuid.UUID | None = Query(default=None),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> ResolutionAnalyticsOut:
    """Compute resolved median/mean hours and unresolved age buckets."""
    return get_resolution_analytics(
        db,
        from_raw=from_date,
        to_raw=to_date,
        category=category,
        department_id=department,
    )


@router.get(
    "/authorities",
    response_model=AuthoritiesAnalyticsOut,
    summary="Per-department workload and median resolution latency (admin only)",
)
def read_analytics_authorities(
    from_date: str | None = Query(default=None, alias="from"),
    to_date: str | None = Query(default=None, alias="to"),
    category: str | None = Query(default=None),
    department: uuid.UUID | None = Query(default=None),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> AuthoritiesAnalyticsOut:
    """Return assigned, in-progress, resolved counts, and median hours per department."""
    return get_authorities_analytics(
        db,
        from_raw=from_date,
        to_raw=to_date,
        category=category,
        department_id=department,
    )


@router.get(
    "/my-department",
    response_model=MyDepartmentAnalyticsOut,
    summary="Department-scoped analytics for the signed-in authority user (authority only)",
)
def read_my_department_analytics(
    from_date: str | None = Query(default=None, alias="from"),
    to_date: str | None = Query(default=None, alias="to"),
    category: str | None = Query(default=None),
    authority: User = Depends(require_roles("authority")),
    db: Session = Depends(get_db),
) -> MyDepartmentAnalyticsOut:
    """Return workload, overview, resolution, and age buckets for caller's department."""
    return get_my_department_analytics(
        db,
        authority=authority,
        from_raw=from_date,
        to_raw=to_date,
        category=category,
    )
