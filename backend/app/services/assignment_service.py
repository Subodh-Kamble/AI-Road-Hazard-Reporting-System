"""Admin queue/workflow and authority assignment management business logic."""

import uuid
from datetime import UTC, datetime

from geoalchemy2 import Geometry
from sqlalchemy import and_, cast, exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.core.config import Settings, get_settings
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from app.models.auth import Department, User
from app.models.hazard import HazardCategory, HazardReport
from app.models.verification import DuplicateMatch
from app.models.workflow import AuthorityAssignment
from app.schemas.assignment import (
    AdminCategoryUpdateRequest,
    AdminReportDetailOut,
    AdminReporterBriefOut,
    AdminReportListItemOut,
    AdminStatusTransitionRequest,
    AssignmentCreateRequest,
    AssignmentOut,
    AuthorityReportDetailOut,
    AuthorityReportListItemOut,
)
from app.schemas.common import PaginatedResponse
from app.schemas.report import ReportOut
from app.services import status_service
from app.services.analysis_service import get_report_analysis
from app.services.audit_service import record_audit_log
from app.services.duplicate_service import get_report_duplicates
from app.services.geospatial_service import VALID_SEVERITIES
from app.services.report_service import (
    _assert_can_view_report,
    _fetch_primary_statuses,
    _to_report_out,
    _validate_active_category,
    get_report,
    get_report_history,
)
from app.services.severity_service import get_report_priority, recalculate_priority
from app.services.verification_service import get_report_verifications


def _serialize_assignment(
    assignment: AuthorityAssignment,
    *,
    department_name: str,
    assignee_name: str | None,
) -> AssignmentOut:
    return AssignmentOut(
        id=assignment.id,
        report_id=assignment.report_id,
        department_id=assignment.department_id,
        department_name=department_name,
        assignee_id=assignment.assignee_id,
        assignee_name=assignee_name,
        assigned_by=assignment.assigned_by,
        is_active=assignment.is_active,
        notes=assignment.notes,
        ended_at=assignment.ended_at,
        created_at=assignment.created_at,
        updated_at=assignment.updated_at,
    )


def _load_assignments_for_reports(
    db: Session,
    report_ids: list[uuid.UUID],
    *,
    active_only: bool = False,
) -> dict[uuid.UUID, list[AssignmentOut]]:
    if not report_ids:
        return {}

    assignee_user = User.__table__.alias("assignee_user")
    stmt = (
        select(
            AuthorityAssignment,
            Department.name.label("department_name"),
            assignee_user.c.name.label("assignee_name"),
        )
        .join(Department, AuthorityAssignment.department_id == Department.id)
        .outerjoin(assignee_user, AuthorityAssignment.assignee_id == assignee_user.c.id)
        .where(AuthorityAssignment.report_id.in_(report_ids))
        .order_by(AuthorityAssignment.created_at.desc(), AuthorityAssignment.id.desc())
    )
    if active_only:
        stmt = stmt.where(AuthorityAssignment.is_active.is_(True))

    grouped: dict[uuid.UUID, list[AssignmentOut]] = {rid: [] for rid in report_ids}
    for row in db.execute(stmt).all():
        assignment, dept_name, assignee_name = row
        grouped[assignment.report_id].append(
            _serialize_assignment(
                assignment,
                department_name=dept_name,
                assignee_name=assignee_name,
            )
        )
    return grouped


def _pending_duplicate_exists_expr():
    return exists(
        select(DuplicateMatch.id).where(
            DuplicateMatch.decision == "pending",
            or_(
                DuplicateMatch.report_id == HazardReport.id,
                DuplicateMatch.candidate_id == HazardReport.id,
            ),
        )
    )


def list_admin_reports(
    db: Session,
    *,
    admin: User,
    status_filter: str | None = None,
    severity_filter: str | None = None,
    category_filter: str | None = None,
    department_id: uuid.UUID | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    search: str | None = None,
    has_pending_duplicate: bool | None = None,
    sort: str = "created",
    page: int = 1,
    page_size: int = 20,
    settings: Settings | None = None,
) -> PaginatedResponse[AdminReportListItemOut]:
    """List and filter non-deleted hazard reports for the admin work queue."""
    resolved = settings or get_settings()
    conditions = [HazardReport.deleted_at.is_(None)]

    if status_filter is not None and status_filter.strip():
        normalized = status_filter.strip().lower()
        if normalized not in status_service.VALID_STATUSES:
            raise ValidationError("Invalid status filter.")
        conditions.append(HazardReport.status == normalized)

    if severity_filter is not None and severity_filter.strip():
        normalized_sev = severity_filter.strip().lower()
        if normalized_sev not in VALID_SEVERITIES:
            raise ValidationError("Invalid severity filter.")
        conditions.append(HazardReport.severity == normalized_sev)

    if category_filter is not None and category_filter.strip():
        cleaned_cat = category_filter.strip()
        if cleaned_cat.lstrip("+-").isdigit():
            cat_id = int(cleaned_cat)
            if cat_id < 1:
                raise ValidationError("Category ID filter must be a positive integer.")
            conditions.append(HazardReport.category_id == cat_id)
        else:
            conditions.append(func.lower(HazardCategory.code) == cleaned_cat.lower())

    if department_id is not None:
        conditions.append(
            exists(
                select(AuthorityAssignment.id).where(
                    AuthorityAssignment.report_id == HazardReport.id,
                    AuthorityAssignment.is_active.is_(True),
                    AuthorityAssignment.department_id == department_id,
                )
            )
        )

    if date_from is not None and date_to is not None and date_from > date_to:
        raise ValidationError("date_from must not be after date_to.")
    if date_from is not None:
        conditions.append(HazardReport.created_at >= date_from)
    if date_to is not None:
        conditions.append(HazardReport.created_at <= date_to)

    if search is not None and search.strip():
        pattern = f"%{search.strip()}%"
        conditions.append(
            or_(
                HazardReport.description.ilike(pattern),
                HazardReport.address_text.ilike(pattern),
                HazardCategory.name.ilike(pattern),
            )
        )

    pending_dup_expr = _pending_duplicate_exists_expr()
    if has_pending_duplicate is True:
        conditions.append(pending_dup_expr)
    elif has_pending_duplicate is False:
        conditions.append(~pending_dup_expr)

    total = int(
        db.scalar(
            select(func.count(HazardReport.id))
            .join(HazardCategory, HazardReport.category_id == HazardCategory.id)
            .where(*conditions)
        )
        or 0
    )

    if sort == "priority":
        order_clauses = (
            HazardReport.priority_score.desc().nulls_last(),
            HazardReport.created_at.desc(),
            HazardReport.id.asc(),
        )
    elif sort == "created":
        order_clauses = (
            HazardReport.created_at.desc(),
            HazardReport.id.asc(),
        )
    else:
        raise ValidationError("sort must be 'priority' or 'created'.")

    rows = db.execute(
        select(
            HazardReport,
            User,
            func.ST_Y(cast(HazardReport.location, Geometry)).label("latitude"),
            func.ST_X(cast(HazardReport.location, Geometry)).label("longitude"),
            pending_dup_expr.label("has_pending_dup"),
        )
        .join(User, HazardReport.user_id == User.id)
        .join(HazardCategory, HazardReport.category_id == HazardCategory.id)
        .options(joinedload(HazardReport.category), joinedload(HazardReport.images))
        .where(*conditions)
        .order_by(*order_clauses)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).unique().all()

    report_ids = [row[0].id for row in rows]
    primary_map = _fetch_primary_statuses(db, [row[0] for row in rows])
    active_assignments = _load_assignments_for_reports(db, report_ids, active_only=True)

    items = [
        AdminReportListItemOut(
            report=_to_report_out(
                report,
                latitude=float(lat),
                longitude=float(lng),
                viewer_id=admin.id,
                api_prefix=resolved.API_V1_PREFIX,
                primary_status=(
                    primary_map.get(report.duplicate_of_id) if report.duplicate_of_id else None
                ),
            ),
            reporter=AdminReporterBriefOut.model_validate(reporter),
            has_pending_duplicate=bool(has_pend),
            active_assignment=(
                active_assignments[report.id][0] if active_assignments[report.id] else None
            ),
        )
        for report, reporter, lat, lng, has_pend in rows
    ]
    return PaginatedResponse(items=items, total=total, page=page, page_size=page_size)


def get_admin_report_detail(
    db: Session,
    *,
    report_id: uuid.UUID,
    admin: User,
    settings: Settings | None = None,
) -> AdminReportDetailOut:
    """Return full administrative case detail for a report."""
    resolved = settings or get_settings()
    report_row = db.execute(
        select(
            HazardReport,
            User,
            func.ST_Y(cast(HazardReport.location, Geometry)).label("latitude"),
            func.ST_X(cast(HazardReport.location, Geometry)).label("longitude"),
        )
        .join(User, HazardReport.user_id == User.id)
        .options(joinedload(HazardReport.category), joinedload(HazardReport.images))
        .where(HazardReport.id == report_id, HazardReport.deleted_at.is_(None))
    ).unique().first()
    if report_row is None:
        raise NotFoundError("Hazard report not found.")

    report, reporter, lat, lng = report_row
    primary_map = _fetch_primary_statuses(db, [report])
    report_out = _to_report_out(
        report,
        latitude=float(lat),
        longitude=float(lng),
        viewer_id=admin.id,
        api_prefix=resolved.API_V1_PREFIX,
        primary_status=(
            primary_map.get(report.duplicate_of_id) if report.duplicate_of_id else None
        ),
    )

    assignments = _load_assignments_for_reports(db, [report.id], active_only=False)[report.id]
    return AdminReportDetailOut(
        report=report_out,
        reporter=AdminReporterBriefOut.model_validate(reporter),
        analysis=get_report_analysis(db, report_id=report.id, viewer=admin),
        duplicates=get_report_duplicates(db, report_id=report.id, settings=resolved),
        votes=get_report_verifications(db, report_id=report.id, viewer=admin),
        priority=get_report_priority(db, report_id=report.id, viewer=admin, settings=resolved),
        assignments=assignments,
        history=get_report_history(db, report_id=report.id, viewer=admin),
    )


def admin_transition_status(
    db: Session,
    *,
    report_id: uuid.UUID,
    admin: User,
    payload: AdminStatusTransitionRequest,
    settings: Settings | None = None,
) -> ReportOut:
    """Execute an admin status transition through status_service with atomic audit log."""
    resolved = settings or get_settings()
    existing = db.scalar(
        select(HazardReport).where(
            HazardReport.id == report_id,
            HazardReport.deleted_at.is_(None),
        )
    )
    if existing is None:
        raise NotFoundError("Hazard report not found.")

    previous_status = existing.status
    updated = status_service.transition(
        report_id,
        payload.to_status,
        admin,
        payload.remarks,
        db=db,
        commit=False,
    )
    record_audit_log(
        db,
        actor_id=admin.id,
        action="report.status_changed",
        entity_type="hazard_report",
        entity_id=updated.id,
        details={
            "from_status": previous_status,
            "to_status": payload.to_status,
            "remarks": payload.remarks,
        },
    )
    db.commit()
    return get_report(
        db,
        report_id=updated.id,
        viewer=admin,
        api_prefix=resolved.API_V1_PREFIX,
    )


def admin_update_report_category(
    db: Session,
    *,
    report_id: uuid.UUID,
    admin: User,
    payload: AdminCategoryUpdateRequest,
    settings: Settings | None = None,
) -> ReportOut:
    """Change report category as admin, audit reason, and recalculate priority."""
    resolved = settings or get_settings()
    report = db.scalar(
        select(HazardReport)
        .where(HazardReport.id == report_id, HazardReport.deleted_at.is_(None))
        .with_for_update()
    )
    if report is None:
        raise NotFoundError("Hazard report not found.")

    _validate_active_category(db, payload.category_id)
    previous_category_id = report.category_id
    report.category_id = payload.category_id
    db.flush()

    record_audit_log(
        db,
        actor_id=admin.id,
        action="report.category_changed",
        entity_type="hazard_report",
        entity_id=report.id,
        details={
            "previous_category_id": previous_category_id,
            "new_category_id": payload.category_id,
            "reason": payload.reason,
        },
    )
    recalculate_priority(db, report.id, settings=resolved, commit=True)
    return get_report(
        db,
        report_id=report.id,
        viewer=admin,
        api_prefix=resolved.API_V1_PREFIX,
    )


def assign_report(
    db: Session,
    *,
    report_id: uuid.UUID,
    admin: User,
    payload: AssignmentCreateRequest,
) -> AssignmentOut:
    """Assign or reassign a hazard report to a department/authority inside one transaction."""
    report = db.scalar(
        select(HazardReport)
        .where(HazardReport.id == report_id, HazardReport.deleted_at.is_(None))
        .with_for_update()
    )
    if report is None:
        raise NotFoundError("Hazard report not found.")

    if report.duplicate_of_id is not None:
        raise ConflictError(
            "Linked duplicate reports cannot be assigned to an authority.",
            code="DUPLICATE_ASSIGNMENT_BLOCKED",
        )

    department = db.scalar(select(Department).where(Department.id == payload.department_id))
    if department is None:
        raise NotFoundError("Department not found.")
    if not department.is_active:
        raise ValidationError("Target department is not active.")

    assignee_name: str | None = None
    if payload.assignee_id is not None:
        assignee = db.scalar(
            select(User)
            .options(joinedload(User.role))
            .where(User.id == payload.assignee_id, User.deleted_at.is_(None))
        )
        if assignee is None:
            raise NotFoundError("Assignee user not found.")
        if (
            not assignee.is_active
            or assignee.role is None
            or assignee.role.name != "authority"
            or assignee.department_id != department.id
        ):
            raise ValidationError(
                "Assignee must be an active authority user belonging to the target department."
            )
        assignee_name = assignee.name

    existing_active = db.scalar(
        select(AuthorityAssignment)
        .where(
            AuthorityAssignment.report_id == report.id,
            AuthorityAssignment.is_active.is_(True),
        )
        .with_for_update()
    )

    now = datetime.now(UTC)
    if existing_active is None:
        # Transition verified -> assigned (or reject invalid statuses cleanly via status_service)
        status_service.transition(
            report.id,
            "assigned",
            admin,
            payload.notes or f"Assigned to {department.name}.",
            db=db,
            commit=False,
        )
        audit_action = "assignment.created"
    else:
        existing_active.is_active = False
        existing_active.ended_at = now
        db.flush()
        if report.status == "in_progress":
            status_service.transition(
                report.id,
                "assigned",
                admin,
                payload.notes or f"Reassigned to {department.name}.",
                db=db,
                commit=False,
            )
        elif report.status != "assigned":
            raise ConflictError(
                f"Cannot reassign report in '{report.status}' status.",
                code="INVALID_TRANSITION",
            )
        audit_action = "assignment.reassigned"

    assignment = AuthorityAssignment(
        report_id=report.id,
        department_id=department.id,
        assignee_id=payload.assignee_id,
        assigned_by=admin.id,
        is_active=True,
        notes=payload.notes,
    )
    try:
        db.add(assignment)
        db.flush()
        record_audit_log(
            db,
            actor_id=admin.id,
            action=audit_action,
            entity_type="authority_assignment",
            entity_id=assignment.id,
            details={
                "report_id": str(report.id),
                "department_id": str(department.id),
                "assignee_id": str(payload.assignee_id) if payload.assignee_id else None,
                "previous_assignment_id": str(existing_active.id) if existing_active else None,
                "notes": payload.notes,
            },
        )

        from app.services.notification_service import notify_assignment

        notify_assignment(
            db,
            assignment_id=assignment.id,
            report_id=report.id,
            department_id=department.id,
            department_name=department.name,
            assignee_id=payload.assignee_id,
            is_reassignment=existing_active is not None,
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ConflictError(
            "Report already has an active assignment.",
            code="ASSIGNMENT_CONFLICT",
        ) from None

    db.refresh(assignment)
    return _serialize_assignment(
        assignment,
        department_name=department.name,
        assignee_name=assignee_name,
    )


def unassign_report(
    db: Session,
    *,
    assignment_id: uuid.UUID,
    admin: User,
    reason: str,
) -> AssignmentOut:
    """End an active assignment, return report to verified via status_service, and audit."""
    assignment = db.scalar(
        select(AuthorityAssignment)
        .where(AuthorityAssignment.id == assignment_id)
        .with_for_update()
    )
    if assignment is None:
        raise NotFoundError("Assignment not found.")
    if not assignment.is_active:
        raise ConflictError("Assignment is already inactive.", code="ASSIGNMENT_NOT_ACTIVE")

    report = db.scalar(
        select(HazardReport)
        .where(HazardReport.id == assignment.report_id, HazardReport.deleted_at.is_(None))
        .with_for_update()
    )
    if report is None:
        raise NotFoundError("Hazard report not found.")

    if report.status in ("resolved", "rejected"):
        raise ConflictError(
            f"Cannot unassign report in '{report.status}' status.",
            code="INVALID_TRANSITION",
        )

    assignment.is_active = False
    assignment.ended_at = datetime.now(UTC)

    if report.status == "in_progress":
        status_service.transition(
            report.id,
            "assigned",
            admin,
            f"Returning to verification queue: {reason}",
            db=db,
            commit=False,
        )
    if report.status in ("assigned", "in_progress"):
        status_service.transition(
            report.id,
            "verified",
            admin,
            reason,
            db=db,
            commit=False,
        )

    record_audit_log(
        db,
        actor_id=admin.id,
        action="assignment.unassigned",
        entity_type="authority_assignment",
        entity_id=assignment.id,
        details={
            "report_id": str(report.id),
            "reason": reason,
        },
    )
    db.commit()

    dept = db.get(Department, assignment.department_id)
    assignee = db.get(User, assignment.assignee_id) if assignment.assignee_id else None
    db.refresh(assignment)
    return _serialize_assignment(
        assignment,
        department_name=dept.name if dept else "",
        assignee_name=assignee.name if assignee else None,
    )


def _authority_assignment_match_expr(authority: User):
    if authority.department_id is None:
        return AuthorityAssignment.assignee_id == authority.id
    return or_(
        AuthorityAssignment.assignee_id == authority.id,
        and_(
            AuthorityAssignment.assignee_id.is_(None),
            AuthorityAssignment.department_id == authority.department_id,
        ),
    )


def list_authority_reports(
    db: Session,
    *,
    authority: User,
    status_filter: str | None = None,
    page: int = 1,
    page_size: int = 20,
    settings: Settings | None = None,
) -> PaginatedResponse[AuthorityReportListItemOut]:
    """List reports actively assigned to the authority user or their unassigned department."""
    resolved = settings or get_settings()
    conditions = [
        HazardReport.deleted_at.is_(None),
        AuthorityAssignment.is_active.is_(True),
        _authority_assignment_match_expr(authority),
    ]
    if status_filter is not None and status_filter.strip():
        normalized = status_filter.strip().lower()
        if normalized not in status_service.VALID_STATUSES:
            raise ValidationError("Invalid status filter.")
        conditions.append(HazardReport.status == normalized)

    total = int(
        db.scalar(
            select(func.count(HazardReport.id))
            .join(AuthorityAssignment, AuthorityAssignment.report_id == HazardReport.id)
            .where(*conditions)
        )
        or 0
    )

    assignee_user = User.__table__.alias("assignee_user")
    rows = db.execute(
        select(
            HazardReport,
            AuthorityAssignment,
            Department.name.label("department_name"),
            assignee_user.c.name.label("assignee_name"),
            func.ST_Y(cast(HazardReport.location, Geometry)).label("latitude"),
            func.ST_X(cast(HazardReport.location, Geometry)).label("longitude"),
        )
        .join(AuthorityAssignment, AuthorityAssignment.report_id == HazardReport.id)
        .join(Department, AuthorityAssignment.department_id == Department.id)
        .outerjoin(assignee_user, AuthorityAssignment.assignee_id == assignee_user.c.id)
        .options(joinedload(HazardReport.category), joinedload(HazardReport.images))
        .where(*conditions)
        .order_by(
            HazardReport.priority_score.desc().nulls_last(),
            HazardReport.created_at.desc(),
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).unique().all()

    primary_map = _fetch_primary_statuses(db, [row[0] for row in rows])
    items = [
        AuthorityReportListItemOut(
            report=_to_report_out(
                report,
                latitude=float(lat),
                longitude=float(lng),
                viewer_id=authority.id,
                api_prefix=resolved.API_V1_PREFIX,
                primary_status=(
                    primary_map.get(report.duplicate_of_id) if report.duplicate_of_id else None
                ),
            ),
            active_assignment=_serialize_assignment(
                assignment,
                department_name=dept_name,
                assignee_name=assignee_name,
            ),
        )
        for report, assignment, dept_name, assignee_name, lat, lng in rows
    ]
    return PaginatedResponse(items=items, total=total, page=page, page_size=page_size)


def get_authority_report_detail(
    db: Session,
    *,
    report_id: uuid.UUID,
    authority: User,
    settings: Settings | None = None,
) -> AuthorityReportDetailOut:
    """Return assigned hazard report detail for an authorized authority user."""
    resolved = settings or get_settings()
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
    _assert_can_view_report(db, report, authority)

    assignments = _load_assignments_for_reports(db, [report.id], active_only=True)[report.id]
    if not assignments:
        raise ForbiddenError("You do not have an active assignment for this report.")

    primary_map = _fetch_primary_statuses(db, [report])
    report_out = _to_report_out(
        report,
        latitude=float(lat),
        longitude=float(lng),
        viewer_id=authority.id,
        api_prefix=resolved.API_V1_PREFIX,
        primary_status=(
            primary_map.get(report.duplicate_of_id) if report.duplicate_of_id else None
        ),
    )

    return AuthorityReportDetailOut(
        report=report_out,
        active_assignment=assignments[0],
        analysis=get_report_analysis(db, report_id=report.id, viewer=authority),
        priority=get_report_priority(db, report_id=report.id, viewer=authority, settings=resolved),
        history=get_report_history(db, report_id=report.id, viewer=authority),
    )


def start_assigned_report(
    db: Session,
    *,
    report_id: uuid.UUID,
    authority: User,
    remarks: str | None = None,
    settings: Settings | None = None,
) -> ReportOut:
    """Transition an assigned report to `in_progress` by its authorized assignee."""
    resolved = settings or get_settings()
    updated = status_service.transition(
        report_id,
        "in_progress",
        authority,
        remarks or "Work started by authority.",
        db=db,
        commit=False,
    )
    record_audit_log(
        db,
        actor_id=authority.id,
        action="authority.work_started",
        entity_type="hazard_report",
        entity_id=updated.id,
        details={"remarks": remarks},
    )
    db.commit()
    return get_report(
        db,
        report_id=updated.id,
        viewer=authority,
        api_prefix=resolved.API_V1_PREFIX,
    )


def resolve_assigned_report(
    db: Session,
    *,
    report_id: uuid.UUID,
    authority: User,
    resolution_notes: str,
    settings: Settings | None = None,
) -> ReportOut:
    """Resolve an `in_progress` report with mandatory resolution notes (`>=10` chars)."""
    resolved = settings or get_settings()
    updated = status_service.transition(
        report_id,
        "resolved",
        authority,
        resolution_notes,
        db=db,
        commit=False,
    )
    record_audit_log(
        db,
        actor_id=authority.id,
        action="authority.report_resolved",
        entity_type="hazard_report",
        entity_id=updated.id,
        details={"resolution_notes": resolution_notes},
    )
    db.commit()
    return get_report(
        db,
        report_id=updated.id,
        viewer=authority,
        api_prefix=resolved.API_V1_PREFIX,
    )
