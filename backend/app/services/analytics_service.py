"""SQL-aggregated analytics service for overview, trends, grid, resolution, and authorities."""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from geoalchemy2 import Geometry
from sqlalchemy import and_, case, cast, exists, func, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.core.exceptions import ForbiddenError, ValidationError
from app.models.auth import Department, User
from app.models.hazard import HazardCategory, HazardReport
from app.models.workflow import AuthorityAssignment
from app.schemas.analytics import (
    AnalyticsOverviewOut,
    AuthoritiesAnalyticsOut,
    CategoryAnalyticsItemOut,
    DepartmentAuthorityStatsOut,
    LocationCellOut,
    LocationsAnalyticsOut,
    MyDepartmentAnalyticsOut,
    OpenAgeBucketsOut,
    ResolutionAnalyticsOut,
    SeverityAnalyticsOut,
    TrendBucketOut,
    TrendsAnalyticsOut,
)
from app.services.geospatial_service import VALID_SEVERITIES
from app.services.status_service import VALID_STATUSES

IST_TZ = ZoneInfo("Asia/Kolkata")
MIN_CELL_M = 50
MAX_CELL_M = 50_000
MAX_LOCATION_CELLS = 1000
UNRESOLVED_STATUSES: tuple[str, ...] = (
    "submitted",
    "under_review",
    "verified",
    "assigned",
    "in_progress",
)


def _parse_ist_bound(raw: str | None, *, is_end: bool) -> datetime | None:
    """Parse ISO date or datetime filter parameter anchored in Asia/Kolkata when date-only/naive."""
    if raw is None or not raw.strip():
        return None
    cleaned = raw.strip()
    if len(cleaned) == 10 and "T" not in cleaned and " " not in cleaned:
        try:
            parsed_date = date.fromisoformat(cleaned)
        except ValueError as exc:
            raise ValidationError(
                f"Invalid date parameter '{cleaned}'. Expected ISO date or datetime."
            ) from exc
        if is_end:
            return datetime(
                parsed_date.year,
                parsed_date.month,
                parsed_date.day,
                23,
                59,
                59,
                999999,
                tzinfo=IST_TZ,
            )
        return datetime(
            parsed_date.year,
            parsed_date.month,
            parsed_date.day,
            0,
            0,
            0,
            0,
            tzinfo=IST_TZ,
        )

    normalized = cleaned.replace("Z", "+00:00") if cleaned.endswith("Z") else cleaned
    try:
        parsed_dt = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValidationError(f"Invalid datetime parameter '{cleaned}'.") from exc
    if parsed_dt.tzinfo is None:
        return parsed_dt.replace(tzinfo=IST_TZ)
    return parsed_dt


def _parse_date_range(
    from_raw: str | None,
    to_raw: str | None,
) -> tuple[datetime | None, datetime | None]:
    from_dt = _parse_ist_bound(from_raw, is_end=False)
    to_dt = _parse_ist_bound(to_raw, is_end=True)
    if from_dt is not None and to_dt is not None and from_dt > to_dt:
        raise ValidationError("from must not be after to.")
    return from_dt, to_dt


def _category_predicate(
    category_filter: str | None,
) -> tuple[ColumnElement[bool] | None, int | None, str | None]:
    """Return report-level category predicate and category-table matching info."""
    if category_filter is None or not category_filter.strip():
        return None, None, None
    cleaned = category_filter.strip()
    if cleaned.lstrip("+-").isdigit():
        cat_id = int(cleaned)
        if cat_id < 1:
            raise ValidationError("Category ID filter must be a positive integer.")
        return HazardReport.category_id == cat_id, cat_id, None

    pred = exists(
        select(HazardCategory.id).where(
            HazardCategory.id == HazardReport.category_id,
            func.lower(HazardCategory.code) == cleaned.lower(),
        )
    )
    return pred, None, cleaned.lower()


def _department_predicate(department_id: uuid.UUID | None) -> ColumnElement[bool] | None:
    if department_id is None:
        return None
    return exists(
        select(AuthorityAssignment.id).where(
            AuthorityAssignment.report_id == HazardReport.id,
            AuthorityAssignment.is_active.is_(True),
            AuthorityAssignment.department_id == department_id,
        )
    )


def _build_report_conditions(
    *,
    from_raw: str | None = None,
    to_raw: str | None = None,
    category: str | None = None,
    department_id: uuid.UUID | None = None,
    primary_only: bool | None = True,
) -> list[ColumnElement[bool]]:
    """Build SQLAlchemy WHERE predicates for non-deleted reports with common filters."""
    from_dt, to_dt = _parse_date_range(from_raw, to_raw)
    conditions: list[ColumnElement[bool]] = [HazardReport.deleted_at.is_(None)]

    if primary_only is True:
        conditions.append(HazardReport.duplicate_of_id.is_(None))
    elif primary_only is False:
        conditions.append(HazardReport.duplicate_of_id.is_not(None))

    if from_dt is not None:
        conditions.append(HazardReport.created_at >= from_dt)
    if to_dt is not None:
        conditions.append(HazardReport.created_at <= to_dt)

    cat_pred, _, _ = _category_predicate(category)
    if cat_pred is not None:
        conditions.append(cat_pred)

    dept_pred = _department_predicate(department_id)
    if dept_pred is not None:
        conditions.append(dept_pred)

    return conditions


def get_overview_analytics(
    db: Session,
    *,
    from_raw: str | None = None,
    to_raw: str | None = None,
    category: str | None = None,
    department_id: uuid.UUID | None = None,
) -> AnalyticsOverviewOut:
    """Aggregate overall primary counts, status breakdown, pending, critical, and duplicates."""
    primary_conditions = _build_report_conditions(
        from_raw=from_raw,
        to_raw=to_raw,
        category=category,
        department_id=department_id,
        primary_only=True,
    )
    dup_conditions = _build_report_conditions(
        from_raw=from_raw,
        to_raw=to_raw,
        category=category,
        department_id=department_id,
        primary_only=False,
    )

    rows = db.execute(
        select(
            HazardReport.status,
            func.count(HazardReport.id).label("cnt"),
            func.count(HazardReport.id)
            .filter(HazardReport.severity == "critical")
            .label("critical_cnt"),
        )
        .where(*primary_conditions)
        .group_by(HazardReport.status)
    ).all()

    by_status = {status: 0 for status in sorted(VALID_STATUSES)}
    total = 0
    critical = 0
    for status_name, cnt, crit_cnt in rows:
        count_val = int(cnt or 0)
        by_status[status_name] = count_val
        total += count_val
        critical += int(crit_cnt or 0)

    pending = by_status["submitted"] + by_status["under_review"]
    linked_duplicates = int(
        db.scalar(select(func.count(HazardReport.id)).where(*dup_conditions)) or 0
    )

    return AnalyticsOverviewOut(
        total=total,
        by_status=by_status,
        pending=pending,
        critical=critical,
        linked_duplicates=linked_duplicates,
    )


def get_categories_analytics(
    db: Session,
    *,
    from_raw: str | None = None,
    to_raw: str | None = None,
    category: str | None = None,
    department_id: uuid.UUID | None = None,
) -> list[CategoryAnalyticsItemOut]:
    """Aggregate primary report counts per hazard category."""
    from_dt, to_dt = _parse_date_range(from_raw, to_raw)
    _, cat_id_filter, cat_code_filter = _category_predicate(category)

    join_conditions: list[ColumnElement[bool]] = [
        HazardReport.category_id == HazardCategory.id,
        HazardReport.deleted_at.is_(None),
        HazardReport.duplicate_of_id.is_(None),
    ]
    if from_dt is not None:
        join_conditions.append(HazardReport.created_at >= from_dt)
    if to_dt is not None:
        join_conditions.append(HazardReport.created_at <= to_dt)

    dept_pred = _department_predicate(department_id)
    if dept_pred is not None:
        join_conditions.append(dept_pred)

    cat_where: list[ColumnElement[bool]] = []
    if cat_id_filter is not None:
        cat_where.append(HazardCategory.id == cat_id_filter)
    elif cat_code_filter is not None:
        cat_where.append(func.lower(HazardCategory.code) == cat_code_filter)

    count_expr = func.count(HazardReport.id)
    rows = db.execute(
        select(
            HazardCategory.id,
            HazardCategory.code,
            HazardCategory.name,
            count_expr.label("cnt"),
            func.count(HazardReport.id)
            .filter(HazardReport.status.in_(UNRESOLVED_STATUSES))
            .label("unresolved_cnt"),
            func.count(HazardReport.id)
            .filter(HazardReport.status == "resolved")
            .label("resolved_cnt"),
            func.count(HazardReport.id)
            .filter(HazardReport.severity == "critical")
            .label("critical_cnt"),
        )
        .outerjoin(HazardReport, and_(*join_conditions))
        .where(*cat_where)
        .group_by(HazardCategory.id, HazardCategory.code, HazardCategory.name)
        .order_by(count_expr.desc(), HazardCategory.id.asc())
    ).all()

    return [
        CategoryAnalyticsItemOut(
            category_id=int(cat_id),
            code=code,
            name=name,
            count=int(cnt or 0),
            unresolved=int(unresolved_cnt or 0),
            resolved=int(resolved_cnt or 0),
            critical=int(crit_cnt or 0),
        )
        for cat_id, code, name, cnt, unresolved_cnt, resolved_cnt, crit_cnt in rows
    ]


def get_severity_analytics(
    db: Session,
    *,
    from_raw: str | None = None,
    to_raw: str | None = None,
    category: str | None = None,
    department_id: uuid.UUID | None = None,
) -> SeverityAnalyticsOut:
    """Aggregate primary report counts per severity level."""
    conditions = _build_report_conditions(
        from_raw=from_raw,
        to_raw=to_raw,
        category=category,
        department_id=department_id,
        primary_only=True,
    )

    rows = db.execute(
        select(HazardReport.severity, func.count(HazardReport.id))
        .where(*conditions)
        .group_by(HazardReport.severity)
    ).all()

    by_severity = {sev: 0 for sev in ("critical", "high", "medium", "low")}
    unscored = 0
    total = 0
    for sev_val, cnt in rows:
        count_int = int(cnt or 0)
        total += count_int
        if sev_val is None:
            unscored += count_int
        elif sev_val in VALID_SEVERITIES:
            by_severity[sev_val] = count_int

    return SeverityAnalyticsOut(
        by_severity=by_severity,
        unscored=unscored,
        total=total,
    )


def _truncate_ist_period(d: date, interval: Literal["week", "month"]) -> date:
    if interval == "month":
        return date(d.year, d.month, 1)
    # ISO week starts on Monday matching PostgreSQL date_trunc('week', ...)
    return d - timedelta(days=d.weekday())


def _advance_period(d: date, interval: Literal["week", "month"]) -> date:
    if interval == "week":
        return d + timedelta(days=7)
    if d.month == 12:
        return date(d.year + 1, 1, 1)
    return date(d.year, d.month + 1, 1)


def get_trends_analytics(
    db: Session,
    *,
    interval: Literal["week", "month"] = "week",
    from_raw: str | None = None,
    to_raw: str | None = None,
    category: str | None = None,
    department_id: uuid.UUID | None = None,
) -> TrendsAnalyticsOut:
    """Aggregate time-series buckets in Asia/Kolkata and zero-fill empty intervals."""
    from_dt, to_dt = _parse_date_range(from_raw, to_raw)
    all_conditions = _build_report_conditions(
        from_raw=from_raw,
        to_raw=to_raw,
        category=category,
        department_id=department_id,
        primary_only=None,
    )

    ist_ts = func.timezone("Asia/Kolkata", HazardReport.created_at)
    period_col = func.date(func.date_trunc(interval, ist_ts)).label("period_date")

    rows = db.execute(
        select(
            period_col,
            func.count(HazardReport.id)
            .filter(HazardReport.duplicate_of_id.is_(None))
            .label("primary_cnt"),
            func.count(HazardReport.id)
            .filter(and_(HazardReport.duplicate_of_id.is_(None), HazardReport.status == "resolved"))
            .label("resolved_cnt"),
            func.count(HazardReport.id)
            .filter(HazardReport.duplicate_of_id.is_not(None))
            .label("dup_cnt"),
        )
        .where(*all_conditions)
        .group_by(period_col)
        .order_by(period_col.asc())
    ).all()

    buckets: dict[date, tuple[int, int, int]] = {}
    for p_date, primary_cnt, resolved_cnt, dup_cnt in rows:
        p_val = p_date.date() if isinstance(p_date, datetime) else p_date
        buckets[p_val] = (
            int(primary_cnt or 0),
            int(resolved_cnt or 0),
            int(dup_cnt or 0),
        )

    start_period: date | None = None
    end_period: date | None = None
    if from_dt is not None:
        start_period = _truncate_ist_period(from_dt.astimezone(IST_TZ).date(), interval)
    elif buckets:
        start_period = min(buckets)

    if to_dt is not None:
        end_period = _truncate_ist_period(to_dt.astimezone(IST_TZ).date(), interval)
    elif buckets:
        end_period = max(buckets)

    if start_period is not None and end_period is None:
        end_period = start_period
    elif end_period is not None and start_period is None:
        start_period = end_period
    elif start_period is not None and end_period is not None and buckets:
        if from_dt is None:
            start_period = min(start_period, min(buckets))
        if to_dt is None:
            end_period = max(end_period, max(buckets))

    items: list[TrendBucketOut] = []
    if start_period is not None and end_period is not None and start_period <= end_period:
        cursor = start_period
        while cursor <= end_period:
            cnt, res_cnt, dup_cnt = buckets.get(cursor, (0, 0, 0))
            items.append(
                TrendBucketOut(
                    period=cursor.isoformat(),
                    count=cnt,
                    resolved=res_cnt,
                    linked_duplicates=dup_cnt,
                )
            )
            cursor = _advance_period(cursor, interval)

    return TrendsAnalyticsOut(
        interval=interval,
        timezone="Asia/Kolkata",
        items=items,
    )


def get_locations_analytics(
    db: Session,
    *,
    cell_m: int = 500,
    from_raw: str | None = None,
    to_raw: str | None = None,
    category: str | None = None,
    department_id: uuid.UUID | None = None,
) -> LocationsAnalyticsOut:
    """Aggregate report counts into PostGIS metric grid cells centered in WGS84."""
    if cell_m < MIN_CELL_M or cell_m > MAX_CELL_M:
        raise ValidationError(f"cell_m must be between {MIN_CELL_M} and {MAX_CELL_M} meters.")

    all_conditions = _build_report_conditions(
        from_raw=from_raw,
        to_raw=to_raw,
        category=category,
        department_id=department_id,
        primary_only=None,
    )

    geom_3857 = func.ST_Transform(cast(HazardReport.location, Geometry), 3857)
    gx_col = func.floor(func.ST_X(geom_3857) / cell_m).label("gx")
    gy_col = func.floor(func.ST_Y(geom_3857) / cell_m).label("gy")

    grouped_cte = (
        select(
            gx_col,
            gy_col,
            func.count(HazardReport.id)
            .filter(HazardReport.duplicate_of_id.is_(None))
            .label("primary_cnt"),
            func.count(HazardReport.id)
            .filter(
                and_(
                    HazardReport.duplicate_of_id.is_(None),
                    HazardReport.status.in_(UNRESOLVED_STATUSES),
                )
            )
            .label("unresolved_cnt"),
            func.count(HazardReport.id)
            .filter(
                and_(
                    HazardReport.duplicate_of_id.is_(None),
                    HazardReport.severity == "critical",
                )
            )
            .label("critical_cnt"),
            func.count(HazardReport.id)
            .filter(HazardReport.duplicate_of_id.is_not(None))
            .label("dup_cnt"),
        )
        .where(*all_conditions)
        .group_by(gx_col, gy_col)
        .cte("grouped_cells")
    )

    center_geom_4326 = func.ST_Transform(
        func.ST_SetSRID(
            func.ST_MakePoint(
                (grouped_cte.c.gx + 0.5) * cell_m,
                (grouped_cte.c.gy + 0.5) * cell_m,
            ),
            3857,
        ),
        4326,
    )

    rows = db.execute(
        select(
            func.ST_Y(center_geom_4326).label("latitude"),
            func.ST_X(center_geom_4326).label("longitude"),
            grouped_cte.c.primary_cnt,
            grouped_cte.c.unresolved_cnt,
            grouped_cte.c.critical_cnt,
            grouped_cte.c.dup_cnt,
        )
        .order_by(
            grouped_cte.c.primary_cnt.desc(),
            grouped_cte.c.critical_cnt.desc(),
            grouped_cte.c.gx.asc(),
            grouped_cte.c.gy.asc(),
        )
        .limit(MAX_LOCATION_CELLS)
    ).all()

    return LocationsAnalyticsOut(
        cell_m=cell_m,
        items=[
            LocationCellOut(
                latitude=round(float(lat), 6),
                longitude=round(float(lng), 6),
                count=int(cnt or 0),
                unresolved=int(unresolved_cnt or 0),
                critical=int(crit_cnt or 0),
                linked_duplicates=int(dup_cnt or 0),
            )
            for lat, lng, cnt, unresolved_cnt, crit_cnt, dup_cnt in rows
        ],
    )


def get_resolution_analytics(
    db: Session,
    *,
    from_raw: str | None = None,
    to_raw: str | None = None,
    category: str | None = None,
    department_id: uuid.UUID | None = None,
) -> ResolutionAnalyticsOut:
    """Compute resolved median/mean resolution hours and open report age buckets in SQL."""
    conditions = _build_report_conditions(
        from_raw=from_raw,
        to_raw=to_raw,
        category=category,
        department_id=department_id,
        primary_only=True,
    )

    resolve_hours_expr = (
        func.extract("epoch", HazardReport.resolved_at - HazardReport.created_at) / 3600.0
    )
    resolved_row = db.execute(
        select(
            func.count(HazardReport.id).label("resolved_count"),
            func.percentile_cont(0.5).within_group(resolve_hours_expr).label("median_hours"),
            func.avg(resolve_hours_expr).label("mean_hours"),
        ).where(
            *conditions,
            HazardReport.status == "resolved",
            HazardReport.resolved_at.is_not(None),
        )
    ).one()

    open_age_hours_expr = (
        func.extract("epoch", func.clock_timestamp() - HazardReport.created_at) / 3600.0
    )
    open_row = db.execute(
        select(
            func.count(HazardReport.id).filter(open_age_hours_expr < 24.0).label("lt_24h"),
            func.count(HazardReport.id)
            .filter(and_(open_age_hours_expr >= 24.0, open_age_hours_expr < 72.0))
            .label("d1_to_3"),
            func.count(HazardReport.id)
            .filter(and_(open_age_hours_expr >= 72.0, open_age_hours_expr < 168.0))
            .label("d3_to_7"),
            func.count(HazardReport.id)
            .filter(and_(open_age_hours_expr >= 168.0, open_age_hours_expr < 720.0))
            .label("d7_to_30"),
            func.count(HazardReport.id).filter(open_age_hours_expr >= 720.0).label("gt_30d"),
        ).where(
            *conditions,
            HazardReport.status.in_(UNRESOLVED_STATUSES),
        )
    ).one()

    resolved_count = int(resolved_row.resolved_count or 0)
    median_hours = (
        round(float(resolved_row.median_hours), 2)
        if resolved_count > 0 and resolved_row.median_hours is not None
        else None
    )
    mean_hours = (
        round(float(resolved_row.mean_hours), 2)
        if resolved_count > 0 and resolved_row.mean_hours is not None
        else None
    )

    return ResolutionAnalyticsOut(
        resolved_count=resolved_count,
        median_hours=median_hours,
        mean_hours=mean_hours,
        open_age_buckets=OpenAgeBucketsOut(
            lt_24h=int(open_row.lt_24h or 0),
            d1_to_3=int(open_row.d1_to_3 or 0),
            d3_to_7=int(open_row.d3_to_7 or 0),
            d7_to_30=int(open_row.d7_to_30 or 0),
            gt_30d=int(open_row.gt_30d or 0),
        ),
    )


def get_authorities_analytics(
    db: Session,
    *,
    from_raw: str | None = None,
    to_raw: str | None = None,
    category: str | None = None,
    department_id: uuid.UUID | None = None,
) -> AuthoritiesAnalyticsOut:
    """Compute per-department assigned, in-progress, resolved counts and median resolution hours."""
    from_dt, to_dt = _parse_date_range(from_raw, to_raw)
    cat_pred, _, _ = _category_predicate(category)

    report_filters: list[ColumnElement[bool]] = [
        HazardReport.id == AuthorityAssignment.report_id,
        HazardReport.deleted_at.is_(None),
        HazardReport.duplicate_of_id.is_(None),
    ]
    if from_dt is not None:
        report_filters.append(HazardReport.created_at >= from_dt)
    if to_dt is not None:
        report_filters.append(HazardReport.created_at <= to_dt)
    if cat_pred is not None:
        report_filters.append(cat_pred)

    dept_where: list[ColumnElement[bool]] = []
    if department_id is not None:
        dept_where.append(Department.id == department_id)
    else:
        dept_where.append(Department.is_active.is_(True))

    resolve_hours_expr = (
        func.extract("epoch", HazardReport.resolved_at - HazardReport.created_at) / 3600.0
    )
    resolved_only_hours = case(
        (
            and_(
                HazardReport.status == "resolved",
                HazardReport.resolved_at.is_not(None),
            ),
            resolve_hours_expr,
        ),
        else_=None,
    )

    rows = db.execute(
        select(
            Department.id,
            Department.name,
            func.count(HazardReport.id)
            .filter(HazardReport.status == "assigned")
            .label("assigned_cnt"),
            func.count(HazardReport.id)
            .filter(HazardReport.status == "in_progress")
            .label("in_progress_cnt"),
            func.count(HazardReport.id)
            .filter(HazardReport.status == "resolved")
            .label("resolved_cnt"),
            func.percentile_cont(0.5)
            .within_group(resolved_only_hours)
            .label("median_hours"),
        )
        .outerjoin(
            AuthorityAssignment,
            and_(
                AuthorityAssignment.department_id == Department.id,
                AuthorityAssignment.is_active.is_(True),
            ),
        )
        .outerjoin(HazardReport, and_(*report_filters))
        .where(*dept_where)
        .group_by(Department.id, Department.name)
        .order_by(Department.name.asc())
    ).all()

    items: list[DepartmentAuthorityStatsOut] = []
    for dept_id, dept_name, assigned_cnt, in_prog_cnt, resolved_cnt, median_val in rows:
        res_int = int(resolved_cnt or 0)
        items.append(
            DepartmentAuthorityStatsOut(
                department_id=dept_id,
                department_name=dept_name,
                assigned=int(assigned_cnt or 0),
                in_progress=int(in_prog_cnt or 0),
                resolved=res_int,
                median_hours=(
                    round(float(median_val), 2)
                    if res_int > 0 and median_val is not None
                    else None
                ),
            )
        )
    return AuthoritiesAnalyticsOut(items=items)


def get_my_department_analytics(
    db: Session,
    *,
    authority: User,
    from_raw: str | None = None,
    to_raw: str | None = None,
    category: str | None = None,
) -> MyDepartmentAnalyticsOut:
    """Return analytics strictly scoped to the signed-in authority user's department."""
    if authority.department_id is None:
        raise ForbiddenError("Authority user is not assigned to any department.")

    dept = db.scalar(select(Department).where(Department.id == authority.department_id))
    if dept is None:
        raise ForbiddenError("Assigned department not found.")

    auth_stats = get_authorities_analytics(
        db,
        from_raw=from_raw,
        to_raw=to_raw,
        category=category,
        department_id=dept.id,
    )
    dept_stat = (
        auth_stats.items[0]
        if auth_stats.items
        else DepartmentAuthorityStatsOut(
            department_id=dept.id,
            department_name=dept.name,
            assigned=0,
            in_progress=0,
            resolved=0,
            median_hours=None,
        )
    )
    overview = get_overview_analytics(
        db,
        from_raw=from_raw,
        to_raw=to_raw,
        category=category,
        department_id=dept.id,
    )
    resolution = get_resolution_analytics(
        db,
        from_raw=from_raw,
        to_raw=to_raw,
        category=category,
        department_id=dept.id,
    )
    return MyDepartmentAnalyticsOut(
        department_id=dept.id,
        department_name=dept.name,
        assigned=dept_stat.assigned,
        in_progress=dept_stat.in_progress,
        resolved=dept_stat.resolved,
        mean_hours=resolution.mean_hours,
        median_hours=resolution.median_hours,
        overview=overview,
        open_age_buckets=resolution.open_age_buckets,
        generated_at=datetime.now(UTC),
    )
