"""Audit log helper ensuring admin mutations are recorded atomically without secrets."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.models.workflow import AuditLog

_last_audit_ts: datetime | None = None


def _next_audit_timestamp() -> datetime:
    """Return a monotonically increasing UTC timestamp for deterministic audit ordering."""
    global _last_audit_ts
    now = datetime.now(UTC)
    if _last_audit_ts is not None and now <= _last_audit_ts:
        now = _last_audit_ts + timedelta(microseconds=1)
    _last_audit_ts = now
    return now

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


_SENSITIVE_KEY_TOKENS = (
    "password",
    "token",
    "secret",
    "api_key",
    "authorization",
    "cookie",
)


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    if lowered in _SENSITIVE_KEYS:
        return True
    return any(tok in lowered for tok in _SENSITIVE_KEY_TOKENS)


def sanitize_audit_details(value: Any) -> Any:
    """Recursively redact sensitive keys and coerce non-JSON primitives cleanly."""
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if _is_sensitive_key(key_str):
                continue
            sanitized[key_str] = sanitize_audit_details(item)
        return sanitized
    if isinstance(value, list):
        return [sanitize_audit_details(item) for item in value]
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
        details=sanitize_audit_details(details) if details is not None else None,
        created_at=_next_audit_timestamp(),
    )
    db.add(entry)
    return entry
