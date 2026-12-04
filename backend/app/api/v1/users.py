"""Self-service profile and admin user management endpoints."""

import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.v1.deps import get_current_user, require_roles
from app.database.session import get_db
from app.models.auth import User
from app.schemas.auth import UserResponse
from app.schemas.common import PaginatedResponse
from app.schemas.user import (
    AdminUserCreateRequest,
    AdminUserResponse,
    AdminUserUpdateRequest,
    PasswordChangeRequest,
    UserProfileUpdateRequest,
)
from app.services.auth_service import to_user_response
from app.services.user_service import (
    change_own_password,
    create_managed_user,
    get_managed_user,
    list_users,
    soft_delete_user,
    update_managed_user,
    update_own_profile,
)

router = APIRouter(prefix="/users", tags=["users"])


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Get signed-in user profile",
)
def read_own_profile(current_user: User = Depends(get_current_user)) -> UserResponse:
    """Return the authenticated user's profile."""
    return to_user_response(current_user)


@router.patch(
    "/me",
    response_model=UserResponse,
    summary="Update signed-in user name or phone",
)
def patch_own_profile(
    payload: UserProfileUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserResponse:
    """Update name and/or phone for the authenticated user."""
    return update_own_profile(db, current_user=current_user, payload=payload)


@router.post(
    "/me/password",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Change signed-in user password",
)
def change_password(
    payload: PasswordChangeRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    """Change password after verifying the current password and revoke refresh tokens."""
    change_own_password(db, current_user=current_user, payload=payload)


@router.get(
    "",
    response_model=PaginatedResponse[AdminUserResponse],
    summary="List users (admin only)",
)
def admin_list_users(
    role: str | None = Query(default=None),
    active: bool | None = Query(default=None),
    department: uuid.UUID | None = Query(default=None),
    search: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> PaginatedResponse[AdminUserResponse]:
    """Return a paginated, filtered list of non-deleted users."""
    return list_users(
        db,
        role=role,
        active=active,
        department_id=department,
        search=search,
        page=page,
        page_size=page_size,
    )


@router.post(
    "",
    response_model=AdminUserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an authority or admin user (admin only)",
)
def admin_create_user(
    payload: AdminUserCreateRequest,
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> AdminUserResponse:
    """Provision a new authority or admin user with a temporary password."""
    return create_managed_user(db, actor=admin, payload=payload)


@router.get(
    "/{user_id}",
    response_model=AdminUserResponse,
    summary="Get user by ID (admin only)",
)
def admin_get_user(
    user_id: uuid.UUID,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> AdminUserResponse:
    """Fetch user details by ID."""
    return get_managed_user(db, user_id=user_id)


@router.patch(
    "/{user_id}",
    response_model=AdminUserResponse,
    summary="Update user role, department, or active status (admin only)",
)
def admin_update_user(
    user_id: uuid.UUID,
    payload: AdminUserUpdateRequest,
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> AdminUserResponse:
    """Update a user's role, department, or active status with safety guards and auditing."""
    return update_managed_user(db, actor=admin, user_id=user_id, payload=payload)


@router.delete(
    "/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete user (admin only)",
)
def admin_delete_user(
    user_id: uuid.UUID,
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> None:
    """Soft-delete a user account and revoke all active refresh tokens."""
    soft_delete_user(db, actor=admin, user_id=user_id)
