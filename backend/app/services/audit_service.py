"""Audit log helper ensuring admin mutations are recorded atomically without secrets."""

import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.models.workflow import AuditLog

_SENSITIVE_KEYS = frozenset(
    {
        "password",
        "password_hash",
        "temporary_password",
        "current_password",
        "new_password",
        "token",
        "token_hash",
        "refresh_token",
        "access_token",
        "secret",
        "secret_key",
    }
)


def _sanitize_details(value: Any) -> Any:
    """Recursively redact sensitive keys and coerce non-JSON primitives cleanly."""
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if key_str.lower() in _SENSITIVE_KEYS:
                continue
            sanitized[key_str] = _sanitize_details(item)
        return sanitized
    if isinstance(value, list):
        return [_sanitize_details(item) for item in value]
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Decimal):
        return str(value)
    return value


def record_audit_log(
    db: Session,
    *,
    actor_id: uuid.UUID,
    action: str,
    entity_type: str,
    entity_id: str | uuid.UUID | int,
    details: dict[str, Any] | None = None,
) -> AuditLog:
    """Stage an AuditLog row in the active transaction without committing."""
    entry = AuditLog(
        actor_id=actor_id,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id),
        details=_sanitize_details(details) if details is not None else None,
    )
    db.add(entry)
    return entry
