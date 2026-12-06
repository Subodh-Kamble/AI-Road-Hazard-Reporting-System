"""Thin API endpoints for B14 user-scoped in-app notifications."""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.v1.deps import get_current_user
from app.database.session import get_db
from app.models.auth import User
from app.schemas.common import PaginatedResponse
from app.schemas.notification import MarkAllReadOut, NotificationOut, UnreadCountOut
from app.services.notification_service import (
    get_unread_count,
    list_notifications,
    mark_all_notifications_read,
    mark_notification_read,
)

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get(
    "",
    response_model=PaginatedResponse[NotificationOut],
    summary="List current user's notifications with optional unread filter",
)
def read_notifications(
    unread: bool | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PaginatedResponse[NotificationOut]:
    """Return paginated notifications belonging to the authenticated user."""
    return list_notifications(
        db,
        current_user=current_user,
        unread=unread,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/unread-count",
    response_model=UnreadCountOut,
    summary="Get unread notification count for current user",
)
def read_unread_notification_count(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UnreadCountOut:
    """Count unread notifications for the signed-in user."""
    return get_unread_count(db, current_user=current_user)


@router.post(
    "/{notification_id}/read",
    response_model=NotificationOut,
    summary="Mark a single notification belonging to current user as read",
)
def post_mark_notification_read(
    notification_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> NotificationOut:
    """Mark one owned notification as read (404 if absent or belongs to another user)."""
    return mark_notification_read(
        db,
        notification_id=notification_id,
        current_user=current_user,
    )


@router.post(
    "/read-all",
    response_model=MarkAllReadOut,
    summary="Mark all unread notifications for current user as read",
)
def post_mark_all_notifications_read(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MarkAllReadOut:
    """Mark every unread notification owned by the current user as read."""
    return mark_all_notifications_read(db, current_user=current_user)
