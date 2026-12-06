"""In-app notification creation triggers (idempotent in-transaction) and user query/read service."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError
from app.models.auth import Role, User
from app.models.workflow import Notification
from app.schemas.common import PaginatedResponse
from app.schemas.notification import MarkAllReadOut, NotificationOut, UnreadCountOut

_last_notif_ts: datetime | None = None


def _next_notification_timestamp() -> datetime:
    """Return strictly increasing UTC timestamps for deterministic notification ordering."""
    global _last_notif_ts
    now = datetime.now(UTC)
    if _last_notif_ts is not None and now <= _last_notif_ts:
        now = _last_notif_ts + timedelta(microseconds=1)
    _last_notif_ts = now
    return now


def create_notifications_idempotent(
    db: Session,
    *,
    recipient_ids: list[uuid.UUID],
    report_id: uuid.UUID | None,
    message: str,
    event_key: str,
) -> None:
    """Insert notifications in the active transaction, ignoring retries with the same event_key."""
    unique_ids = list(dict.fromkeys(recipient_ids))
    if not unique_ids:
        return

    rows = []
    for uid in unique_ids:
        ts = _next_notification_timestamp()
        rows.append(
            {
                "id": uuid.uuid4(),
                "user_id": uid,
                "report_id": report_id,
                "message": message,
                "event_key": event_key,
                "read_at": None,
                "created_at": ts,
                "updated_at": ts,
            }
        )

    stmt = (
        pg_insert(Notification)
        .values(rows)
        .on_conflict_do_nothing(
            index_elements=["user_id", "event_key"],
            index_where=text("event_key IS NOT NULL"),
        )
    )
    db.execute(stmt)


def notify_status_changed(
    db: Session,
    *,
    owner_id: uuid.UUID,
    report_id: uuid.UUID,
    from_status: str,
    to_status: str,
    history_id: uuid.UUID,
) -> None:
    """Notify report owner in-transaction when their report status changes."""
    create_notifications_idempotent(
        db,
        recipient_ids=[owner_id],
        report_id=report_id,
        message=f"Your report status changed from '{from_status}' to '{to_status}'.",
        event_key=f"status:{history_id}",
    )


def notify_duplicate_linked(
    db: Session,
    *,
    duplicate_owner_id: uuid.UUID,
    duplicate_report_id: uuid.UUID,
    primary_report_id: uuid.UUID,
) -> None:
    """Notify report owner in-transaction when their report is linked as a duplicate."""
    create_notifications_idempotent(
        db,
        recipient_ids=[duplicate_owner_id],
        report_id=duplicate_report_id,
        message=(
            "Your report was linked as a duplicate of an existing hazard report "
            f"({primary_report_id})."
        ),
        event_key=f"duplicate_linked:{duplicate_report_id}:{primary_report_id}",
    )


def notify_assignment(
    db: Session,
    *,
    assignment_id: uuid.UUID,
    report_id: uuid.UUID,
    department_id: uuid.UUID,
    department_name: str,
    assignee_id: uuid.UUID | None,
    is_reassignment: bool,
) -> None:
    """Notify assigned authority user (or active department authorities) in-transaction."""
    if assignee_id is not None:
        recipient_ids = [assignee_id]
    else:
        recipient_ids = list(
            db.scalars(
                select(User.id)
                .join(Role, User.role_id == Role.id)
                .where(
                    Role.name == "authority",
                    User.department_id == department_id,
                    User.is_active.is_(True),
                    User.deleted_at.is_(None),
                )
            ).all()
        )

    verb = "reassigned" if is_reassignment else "assigned"
    target = "to you" if assignee_id is not None else f"to department {department_name}"
    create_notifications_idempotent(
        db,
        recipient_ids=recipient_ids,
        report_id=report_id,
        message=f"A hazard report has been {verb} {target}.",
        event_key=f"assignment:{assignment_id}",
    )


def notify_critical_report(
    db: Session,
    *,
    report_id: uuid.UUID,
) -> None:
    """Notify all active non-deleted admins in-transaction when a report becomes critical."""
    admin_ids = list(
        db.scalars(
            select(User.id)
            .join(Role, User.role_id == Role.id)
            .where(
                Role.name == "admin",
                User.is_active.is_(True),
                User.deleted_at.is_(None),
            )
        ).all()
    )
    create_notifications_idempotent(
        db,
        recipient_ids=admin_ids,
        report_id=report_id,
        message=f"Report {report_id} reached critical severity and requires urgent attention.",
        event_key=f"critical_report:{report_id}",
    )


def list_notifications(
    db: Session,
    *,
    current_user: User,
    unread: bool | None = None,
    page: int = 1,
    page_size: int = 20,
) -> PaginatedResponse[NotificationOut]:
    """List current user's notifications with optional unread filter and pagination."""
    conditions = [Notification.user_id == current_user.id]
    if unread is True:
        conditions.append(Notification.read_at.is_(None))
    elif unread is False:
        conditions.append(Notification.read_at.is_not(None))

    total = int(db.scalar(select(func.count(Notification.id)).where(*conditions)) or 0)
    rows = db.scalars(
        select(Notification)
        .where(*conditions)
        .order_by(Notification.created_at.desc(), Notification.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    return PaginatedResponse(
        items=[NotificationOut.model_validate(row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


def get_unread_count(db: Session, *, current_user: User) -> UnreadCountOut:
    """Return unread notification count for the authenticated user."""
    count = int(
        db.scalar(
            select(func.count(Notification.id)).where(
                Notification.user_id == current_user.id,
                Notification.read_at.is_(None),
            )
        )
        or 0
    )
    return UnreadCountOut(unread_count=count)


def mark_notification_read(
    db: Session,
    *,
    notification_id: uuid.UUID,
    current_user: User,
) -> NotificationOut:
    """Mark one notification belonging to current_user as read (404 if missing or foreign)."""
    notif = db.scalar(
        select(Notification).where(
            Notification.id == notification_id,
            Notification.user_id == current_user.id,
        )
    )
    if notif is None:
        raise NotFoundError("Notification not found.")

    if notif.read_at is None:
        notif.read_at = datetime.now(UTC)
        db.commit()
        db.refresh(notif)

    return NotificationOut.model_validate(notif)


def mark_all_notifications_read(db: Session, *, current_user: User) -> MarkAllReadOut:
    """Mark all unread notifications belonging to current_user as read."""
    now = datetime.now(UTC)
    result = db.execute(
        update(Notification)
        .where(
            Notification.user_id == current_user.id,
            Notification.read_at.is_(None),
        )
        .values(read_at=now, updated_at=now)
    )
    db.commit()
    marked = int(result.rowcount or 0)
    return MarkAllReadOut(marked_read=marked, unread_count=0)
