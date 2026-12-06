"""Pydantic response schemas for B13 admin and authority analytics APIs."""

import uuid
from datetime import datetime

from pydantic import BaseModel


class AnalyticsOverviewOut(BaseModel):
    """Summary counts for primary reports, statuses, pending, critical, and duplicates."""

    total: int
    by_status: dict[str, int]
    pending: int
    critical: int
    linked_duplicates: int


class CategoryAnalyticsItemOut(BaseModel):
    """Per-category report volume and state breakdown."""

    category_id: int
    code: str
    name: str
    count: int
    unresolved: int
    resolved: int
    critical: int


class SeverityAnalyticsOut(BaseModel):
    """Severity distribution across primary non-deleted reports."""

    by_severity: dict[str, int]
    unscored: int
    total: int


class TrendBucketOut(BaseModel):
    """Single Asia/Kolkata week or month trend bucket."""

    period: str
    count: int
    resolved: int
    linked_duplicates: int


class TrendsAnalyticsOut(BaseModel):
    """Time-series trend response with zero-filled empty periods."""

    interval: str
    timezone: str
    items: list[TrendBucketOut]


class LocationCellOut(BaseModel):
    """PostGIS grid cell summary with cell centre coordinates."""

    latitude: float
    longitude: float
    count: int
    unresolved: int
    critical: int
    linked_duplicates: int


class LocationsAnalyticsOut(BaseModel):
    """Spatial grid hotspot breakdown."""

    cell_m: int
    items: list[LocationCellOut]


class OpenAgeBucketsOut(BaseModel):
    """Age distribution of currently unresolved primary reports."""

    lt_24h: int
    d1_to_3: int
    d3_to_7: int
    d7_to_30: int
    gt_30d: int


class ResolutionAnalyticsOut(BaseModel):
    """Resolution speed statistics and open report age buckets."""

    resolved_count: int
    median_hours: float | None
    mean_hours: float | None
    open_age_buckets: OpenAgeBucketsOut


class DepartmentAuthorityStatsOut(BaseModel):
    """Per-department workload and median resolution time."""

    department_id: uuid.UUID
    department_name: str
    assigned: int
    in_progress: int
    resolved: int
    median_hours: float | None


class AuthoritiesAnalyticsOut(BaseModel):
    """Admin analytics across all matching departments."""

    items: list[DepartmentAuthorityStatsOut]


class MyDepartmentAnalyticsOut(BaseModel):
    """Authority self-scoped analytics for the caller's own department."""

    department_id: uuid.UUID
    department_name: str
    assigned: int
    in_progress: int
    resolved: int
    mean_hours: float | None
    median_hours: float | None
    overview: AnalyticsOverviewOut
    open_age_buckets: OpenAgeBucketsOut
    generated_at: datetime
