"""Pydantic response schemas for B14 in-app notifications."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class NotificationOut(BaseModel):
    """Serialized user notification entry."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    report_id: uuid.UUID | None
    message: str
    read_at: datetime | None
    created_at: datetime


class UnreadCountOut(BaseModel):
    """Unread notification counter for the current user."""

    unread_count: int


class MarkAllReadOut(BaseModel):
    """Result summary after marking all notifications as read."""

    marked_read: int
    unread_count: int
