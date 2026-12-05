"""FastAPI authentication and role-based access control (RBAC) dependencies."""

import uuid
from collections.abc import Callable

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.ai.base import HazardDetector
from app.ai.factory import get_detector
from app.core.config import Settings, get_settings
from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.core.security import decode_access_token
from app.database.session import get_db, get_session_factory
from app.models.auth import User

bearer_scheme = HTTPBearer(auto_error=False)


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> User:
    """Authenticate Bearer JWT and load the active user from PostgreSQL on every request."""
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not credentials.credentials
    ):
        raise UnauthorizedError("Authentication required.")

    payload = decode_access_token(credentials.credentials, settings=settings)
    try:
        user_id = uuid.UUID(str(payload["sub"]))
    except ValueError:
        raise UnauthorizedError("Invalid access token.") from None

    user = db.scalar(
        select(User)
        .options(joinedload(User.role), joinedload(User.department))
        .where(User.id == user_id)
    )
    if user is None or not user.is_active or user.deleted_at is not None:
        raise UnauthorizedError("User account is inactive or no longer exists.")

    return user


def require_roles(*allowed_roles: str) -> Callable[[User], User]:
    """Return a dependency enforcing that the authenticated user holds an allowed role."""
    if not allowed_roles:
        raise ValueError("require_roles requires at least one role name.")
    allowed_set = set(allowed_roles)

    def _role_guard(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role.name not in allowed_set:
            raise ForbiddenError("You do not have permission to perform this action.")
        return current_user

    return _role_guard


def get_detector_dep(settings: Settings = Depends(get_settings)) -> HazardDetector:
    """Resolve the configured HazardDetector implementation."""
    return get_detector(settings)


def get_background_session_factory() -> Callable[[], Session]:
    """Provide a session factory for FastAPI background tasks."""
    return get_session_factory()
