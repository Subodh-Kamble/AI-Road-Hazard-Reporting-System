"""Read-only service for report timelines, audit log queries, and authority activity."""

import uuid
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.core.exceptions import NotFoundError, ValidationError
from app.models.auth import User
from app.models.hazard import HazardReport
from app.models.workflow import AuditLog, AuthorityAssignment, ReportStatusHistory
from app.schemas.audit import (
    AuditLogOut,
    AuthorityActivityItemOut,
    AuthorityActivityOut,
    AuthorityActivitySummaryOut,
    ReportTimelineEntryOut,
)
from app.schemas.common import PaginatedResponse
from app.services.audit_service import sanitize_audit_details
from app.services.report_service import _assert_can_view_report


def get_report_timeline(
    db: Session,
    *,
    report_id: uuid.UUID,
    viewer: User,
) -> list[ReportTimelineEntryOut]:
    """Return chronological status timeline with role-based actor and remark visibility."""
    report = db.scalar(select(HazardReport).where(HazardReport.id == report_id))
    if report is None:
        raise NotFoundError("Hazard report not found.")

    _assert_can_view_report(db, report, viewer)
    is_admin = viewer.role is not None and viewer.role.name == "admin"

    rows = db.scalars(
        select(ReportStatusHistory)
        .where(ReportStatusHistory.report_id == report_id)
        .order_by(ReportStatusHistory.created_at.asc(), ReportStatusHistory.id.asc())
    ).all()

    actor_ids = {row.changed_by for row in rows if row.changed_by is not None}
    actors_by_id: dict[uuid.UUID, User] = {}
    if actor_ids:
        actors = db.scalars(
            select(User)
            .options(joinedload(User.role), joinedload(User.department))
            .where(User.id.in_(actor_ids))
        ).all()
        actors_by_id = {u.id: u for u in actors}

    timeline: list[ReportTimelineEntryOut] = []
    for row in rows:
        actor = actors_by_id.get(row.changed_by)
        actor_role = actor.role.name if (actor and actor.role) else "system"
        actor_dept = (
            actor.department.name
            if (actor and actor.department and actor_role == "authority")
            else None
        )
        timeline.append(
            ReportTimelineEntryOut(
                id=row.id,
                from_status=row.from_status,
                to_status=row.to_status,
                remarks=row.remarks,
                actor_role=actor_role,
                actor_department=actor_dept,
                actor_name=(actor.name if (is_admin and actor is not None) else None),
                created_at=row.created_at,
            )
        )
    return timeline


def list_audit_logs(
    db: Session,
    *,
    actor_id: uuid.UUID | None = None,
    action: str | None = None,
    entity: str | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    page: int = 1,
    page_size: int = 20,
) -> PaginatedResponse[AuditLogOut]:
    """Query sanitized audit logs with actor, action, entity, and date filters."""
    conditions = []

    if actor_id is not None:
        conditions.append(AuditLog.actor_id == actor_id)

    if action is not None and action.strip():
        conditions.append(func.lower(AuditLog.action) == action.strip().lower())

    if entity_type is not None and entity_type.strip():
        conditions.append(func.lower(AuditLog.entity_type) == entity_type.strip().lower())

    if entity_id is not None and entity_id.strip():
        conditions.append(AuditLog.entity_id == entity_id.strip())

    if entity is not None and entity.strip():
        cleaned_entity = entity.strip()
        conditions.append(
            or_(
                AuditLog.entity_id == cleaned_entity,
                func.lower(AuditLog.entity_type) == cleaned_entity.lower(),
            )
        )

    if date_from is not None and date_to is not None and date_from > date_to:
        raise ValidationError("date_from must not be after date_to.")
    if date_from is not None:
        conditions.append(AuditLog.created_at >= date_from)
    if date_to is not None:
        conditions.append(AuditLog.created_at <= date_to)

    total = int(db.scalar(select(func.count(AuditLog.id)).where(*conditions)) or 0)
    rows = db.execute(
        select(AuditLog, User.name, User.email)
        .outerjoin(User, AuditLog.actor_id == User.id)
        .where(*conditions)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    items = [
        AuditLogOut(
            id=row.id,
            actor_id=row.actor_id,
            actor_name=actor_name,
            actor_email=actor_email,
            action=row.action,
            entity_type=row.entity_type,
            entity_id=row.entity_id,
            details=(sanitize_audit_details(row.details) if row.details is not None else None),
            created_at=row.created_at,
        )
        for row, actor_name, actor_email in rows
    ]
    return PaginatedResponse(items=items, total=total, page=page, page_size=page_size)


def get_authority_activity(
    db: Session,
    *,
    authority_user_id: uuid.UUID,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    page: int = 1,
    page_size: int = 20,
) -> AuthorityActivityOut:
    """Return assignment summary and audited actions for a target authority user."""
    user = db.scalar(
        select(User)
        .options(joinedload(User.role), joinedload(User.department))
        .where(User.id == authority_user_id, User.deleted_at.is_(None))
    )
    if user is None:
        raise NotFoundError("Authority user not found.")
    if user.role is None or user.role.name != "authority":
        raise ValidationError("Target user does not have the authority role.")

    if date_from is not None and date_to is not None and date_from > date_to:
        raise ValidationError("date_from must not be after date_to.")

    active_assignments = int(
        db.scalar(
            select(func.count(AuthorityAssignment.id)).where(
                AuthorityAssignment.assignee_id == user.id,
                AuthorityAssignment.is_active.is_(True),
            )
        )
        or 0
    )
    total_assignments = int(
        db.scalar(
            select(func.count(AuthorityAssignment.id)).where(
                AuthorityAssignment.assignee_id == user.id,
            )
        )
        or 0
    )
    started_count = int(
        db.scalar(
            select(func.count(AuditLog.id)).where(
                AuditLog.actor_id == user.id,
                AuditLog.action == "authority.work_started",
            )
        )
        or 0
    )
    resolved_count = int(
        db.scalar(
            select(func.count(AuditLog.id)).where(
                AuditLog.actor_id == user.id,
                AuditLog.action == "authority.report_resolved",
            )
        )
        or 0
    )

    log_conditions = [AuditLog.actor_id == user.id]
    if date_from is not None:
        log_conditions.append(AuditLog.created_at >= date_from)
    if date_to is not None:
        log_conditions.append(AuditLog.created_at <= date_to)

    total_logs = int(db.scalar(select(func.count(AuditLog.id)).where(*log_conditions)) or 0)
    logs = db.scalars(
        select(AuditLog)
        .where(*log_conditions)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    return AuthorityActivityOut(
        authority_id=user.id,
        authority_name=user.name,
        department_id=user.department_id,
        department_name=(user.department.name if user.department else None),
        summary=AuthorityActivitySummaryOut(
            active_assignments=active_assignments,
            total_assignments=total_assignments,
            started_count=started_count,
            resolved_count=resolved_count,
        ),
        items=[
            AuthorityActivityItemOut(
                id=entry.id,
                action=entry.action,
                entity_type=entry.entity_type,
                entity_id=entry.entity_id,
                details=(
                    sanitize_audit_details(entry.details) if entry.details is not None else None
                ),
                created_at=entry.created_at,
            )
            for entry in logs
        ],
        total=total_logs,
        page=page,
        page_size=page_size,
    )
