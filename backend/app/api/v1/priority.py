"""Hazard priority breakdown inspection and admin severity override endpoints."""

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.v1.deps import get_current_user, require_roles
from app.core.config import Settings, get_settings
from app.database.session import get_db
from app.models.auth import User
from app.schemas.priority import PriorityOut, PriorityOverrideRequest
from app.services.severity_service import (
    delete_severity_override,
    get_report_priority,
    set_severity_override,
)

router = APIRouter(prefix="/reports", tags=["priority"])


@router.get(
    "/{report_id}/priority",
    response_model=PriorityOut,
    summary="Get explainable priority breakdown (admins also receive record history)",
)
def read_report_priority(
    report_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PriorityOut:
    """Return priority factors, weights, contributions, and admin-only change history."""
    return get_report_priority(
        db,
        report_id=report_id,
        viewer=current_user,
        settings=settings,
    )


@router.post(
    "/{report_id}/priority/override",
    response_model=PriorityOut,
    summary="Manually override hazard report severity (admin only)",
)
def create_severity_override(
    report_id: uuid.UUID,
    payload: PriorityOverrideRequest,
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PriorityOut:
    """Apply an audited manual severity override that survives score recalculations."""
    return set_severity_override(
        db,
        report_id=report_id,
        severity=payload.severity,
        reason=payload.reason,
        admin=admin,
        settings=settings,
    )


@router.delete(
    "/{report_id}/priority/override",
    response_model=PriorityOut,
    summary="Remove manual severity override and restore computed band (admin only)",
)
def remove_severity_override(
    report_id: uuid.UUID,
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PriorityOut:
    """Clear a manual severity override, restore computed severity band, and audit."""
    return delete_severity_override(
        db,
        report_id=report_id,
        admin=admin,
        settings=settings,
    )
