"""Centralized hazard report status transition engine.

This module is the sole authorized writer of `HazardReport.status` transitions,
enforcing row-level locking (`SELECT ... FOR UPDATE`), role/assignee rules,
mandatory remarks, `resolved_at` lifecycle, and `report_status_history` logging.
"""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, object_session

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    InvalidTransitionError,
    NotFoundError,
    ValidationError,
)
from app.models.auth import User
from app.models.hazard import HazardReport
from app.models.workflow import AuthorityAssignment, ReportStatusHistory

VALID_STATUSES: frozenset[str] = frozenset(
    {
        "submitted",
        "under_review",
        "verified",
        "assigned",
        "in_progress",
        "resolved",
        "rejected",
    }
)

# Maps (from_status, to_status) -> required actor kind ("admin" | "assignee")
ALLOWED_TRANSITIONS: dict[tuple[str, str], str] = {
    ("submitted", "under_review"): "admin",
    ("under_review", "verified"): "admin",
    ("under_review", "rejected"): "admin",
    ("verified", "assigned"): "admin",
    ("verified", "rejected"): "admin",
    ("assigned", "in_progress"): "assignee",
    ("assigned", "verified"): "admin",
    ("in_progress", "resolved"): "assignee",
    ("in_progress", "assigned"): "admin",
    ("resolved", "under_review"): "admin",
    ("rejected", "under_review"): "admin",
}


def _is_assigned_authority(db: Session, *, report_id: uuid.UUID, actor: User) -> bool:
    """Return True if actor is the named assignee or belongs to the assigned department."""
    if actor.role is None or actor.role.name != "authority":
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
        return assignment.assignee_id == actor.id

    return (
        actor.department_id is not None
        and actor.department_id == assignment.department_id
    )


def transition(
    report: HazardReport | uuid.UUID,
    to: str,
    actor: User,
    remarks: str | None = None,
    *,
    db: Session | None = None,
    commit: bool = True,
) -> HazardReport:
    """Transition a hazard report to a new status with row locking and history logging."""
    resolved_db = db or (object_session(report) if isinstance(report, HazardReport) else None)
    if resolved_db is None:
        raise RuntimeError("A database Session is required to transition report status.")

    report_id = report.id if isinstance(report, HazardReport) else report

    locked_report = resolved_db.scalar(
        select(HazardReport)
        .where(HazardReport.id == report_id, HazardReport.deleted_at.is_(None))
        .with_for_update()
    )
    if locked_report is None:
        raise NotFoundError("Hazard report not found.")

    previous_status = locked_report.status
    required_actor = ALLOWED_TRANSITIONS.get((previous_status, to))
    if required_actor is None:
        raise InvalidTransitionError(
            f"Cannot transition report from '{previous_status}' to '{to}'."
        )

    if to == "assigned" and locked_report.duplicate_of_id is not None:
        raise ConflictError(
            "Linked duplicate reports cannot be assigned to an authority.",
            code="DUPLICATE_ASSIGNMENT_BLOCKED",
        )

    if required_actor == "admin" and (actor.role is None or actor.role.name != "admin"):
        raise ForbiddenError("Only an administrator can perform this status transition.")
    if required_actor == "assignee" and not _is_assigned_authority(
        resolved_db,
        report_id=locked_report.id,
        actor=actor,
    ):
        raise ForbiddenError(
            "Only the assigned authority user or department can perform this transition."
        )

    cleaned_remarks = remarks.strip() if remarks is not None else None
    cleaned_remarks = cleaned_remarks or None

    is_reopen = previous_status in ("resolved", "rejected") and to == "under_review"
    if (to in ("rejected", "resolved") or is_reopen) and not cleaned_remarks:
        raise ValidationError("Remarks are required for this status transition.")

    latest_ts = resolved_db.scalar(
        select(func.max(ReportStatusHistory.created_at)).where(
            ReportStatusHistory.report_id == locked_report.id
        )
    )
    entry_ts = datetime.now(UTC)
    if latest_ts is not None and entry_ts <= latest_ts:
        entry_ts = latest_ts + timedelta(microseconds=1)

    locked_report.status = to
    locked_report.resolved_at = entry_ts if to == "resolved" else None

    history_id = uuid.uuid4()
    history_entry = ReportStatusHistory(
        id=history_id,
        report_id=locked_report.id,
        from_status=previous_status,
        to_status=to,
        changed_by=actor.id,
        remarks=cleaned_remarks,
        created_at=entry_ts,
    )
    resolved_db.add(history_entry)

    from app.services.notification_service import notify_status_changed

    notify_status_changed(
        resolved_db,
        owner_id=locked_report.user_id,
        report_id=locked_report.id,
        from_status=previous_status,
        to_status=to,
        history_id=history_id,
    )

    if commit:
        resolved_db.commit()
        resolved_db.refresh(locked_report)
    else:
        resolved_db.flush()

    if is_reopen or to in ("resolved", "rejected"):
        from app.services.severity_service import recalculate_priority

        recalculate_priority(
            resolved_db,
            locked_report.id,
            commit=commit,
            now=entry_ts,
        )
        if commit:
            resolved_db.refresh(locked_report)

    return locked_report
