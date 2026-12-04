"""Business rules for self-service profiles, admin user management, departments, categories."""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
    UnauthorizedError,
    ValidationError,
)
from app.core.security import hash_password, verify_password
from app.models.auth import Department, RefreshToken, Role, User
from app.models.hazard import HazardCategory
from app.schemas.auth import DepartmentSummary, UserResponse
from app.schemas.common import PaginatedResponse
from app.schemas.user import (
    AdminUserCreateRequest,
    AdminUserResponse,
    AdminUserUpdateRequest,
    CategoryResponse,
    CategoryUpdateRequest,
    DepartmentCreateRequest,
    DepartmentResponse,
    DepartmentUpdateRequest,
    PasswordChangeRequest,
    UserProfileUpdateRequest,
)
from app.services.audit_service import record_audit_log
from app.services.auth_service import to_user_response


def to_admin_user_response(user: User) -> AdminUserResponse:
    """Map an ORM User (with loaded role and optional department) to AdminUserResponse."""
    dept = (
        DepartmentSummary.model_validate(user.department)
        if user.department is not None
        else None
    )
    return AdminUserResponse(
        id=user.id,
        name=user.name,
        email=user.email,
        phone=user.phone,
        role=user.role.name,
        department=dept,
        is_active=user.is_active,
        deleted_at=user.deleted_at,
        created_at=user.created_at,
        updated_at=user.updated_at,
    )


def _revoke_all_user_refresh_tokens(db: Session, user_id: uuid.UUID, now: datetime) -> None:
    """Revoke every active refresh token belonging to user_id."""
    db.execute(
        update(RefreshToken)
        .where(
            RefreshToken.user_id == user_id,
            RefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )


def _get_non_deleted_user(db: Session, user_id: uuid.UUID) -> User:
    """Load an active or inactive non-deleted user by ID, or raise NotFoundError."""
    user = db.scalar(
        select(User)
        .options(joinedload(User.role), joinedload(User.department))
        .where(User.id == user_id, User.deleted_at.is_(None))
    )
    if user is None:
        raise NotFoundError("User not found.")
    return user


def _count_active_admins(db: Session) -> int:
    """Count active, non-deleted users with the admin role."""
    count = db.scalar(
        select(func.count(User.id))
        .join(Role, User.role_id == Role.id)
        .where(
            Role.name == "admin",
            User.is_active.is_(True),
            User.deleted_at.is_(None),
        )
    )
    return int(count or 0)


def _validate_department(
    db: Session,
    department_id: uuid.UUID,
    *,
    require_active: bool,
) -> Department:
    """Verify a department exists and optionally that it is active."""
    dept = db.scalar(select(Department).where(Department.id == department_id))
    if dept is None:
        raise NotFoundError("Department not found.")
    if require_active and not dept.is_active:
        raise ValidationError("Department must be active.")
    return dept


def update_own_profile(
    db: Session,
    *,
    current_user: User,
    payload: UserProfileUpdateRequest,
) -> UserResponse:
    """Update only name and/or phone for the signed-in user."""
    fields = payload.model_fields_set
    if "name" in fields:
        if payload.name is None:
            raise ValidationError("Name cannot be null.")
        current_user.name = payload.name
    if "phone" in fields:
        current_user.phone = payload.phone

    db.commit()
    refreshed = _get_non_deleted_user(db, current_user.id)
    return to_user_response(refreshed)


def change_own_password(
    db: Session,
    *,
    current_user: User,
    payload: PasswordChangeRequest,
) -> None:
    """Verify current password, update Argon2 hash, and revoke all refresh tokens."""
    if not verify_password(payload.current_password, current_user.password_hash):
        raise UnauthorizedError("Current password is incorrect.")

    now = datetime.now(UTC)
    current_user.password_hash = hash_password(payload.new_password)
    _revoke_all_user_refresh_tokens(db, current_user.id, now)
    db.commit()


def list_users(
    db: Session,
    *,
    role: str | None = None,
    active: bool | None = None,
    department_id: uuid.UUID | None = None,
    search: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> PaginatedResponse[AdminUserResponse]:
    """Return paginated non-deleted users filtered by role, active state, department, search."""
    conditions = [User.deleted_at.is_(None)]

    if role is not None and role.strip():
        conditions.append(Role.name == role.strip().lower())
    if active is not None:
        conditions.append(User.is_active.is_(active))
    if department_id is not None:
        conditions.append(User.department_id == department_id)
    if search is not None and search.strip():
        pattern = f"%{search.strip()}%"
        conditions.append(or_(User.name.ilike(pattern), User.email.ilike(pattern)))

    total = int(
        db.scalar(
            select(func.count(User.id))
            .join(Role, User.role_id == Role.id)
            .where(*conditions)
        )
        or 0
    )

    rows = db.scalars(
        select(User)
        .join(Role, User.role_id == Role.id)
        .options(joinedload(User.role), joinedload(User.department))
        .where(*conditions)
        .order_by(User.created_at.desc(), User.id.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    return PaginatedResponse(
        items=[to_admin_user_response(row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


def create_managed_user(
    db: Session,
    *,
    actor: User,
    payload: AdminUserCreateRequest,
) -> AdminUserResponse:
    """Admin provisioning of an authority or admin user with an audit log record."""
    target_role = db.scalar(select(Role).where(Role.name == payload.role))
    if target_role is None:
        raise ServiceUnavailableError("System roles are not initialized.")

    existing = db.scalar(select(User).where(func.lower(User.email) == payload.email))
    if existing is not None:
        raise ConflictError("An account with this email already exists.")

    if payload.role == "authority" and payload.department_id is None:
        raise ValidationError("department_id is required for authority users.")
    if payload.department_id is not None:
        _validate_department(
            db,
            payload.department_id,
            require_active=(payload.role == "authority"),
        )

    user = User(
        name=payload.name,
        email=payload.email,
        phone=payload.phone,
        password_hash=hash_password(payload.temporary_password),
        role_id=target_role.id,
        department_id=payload.department_id,
        is_active=payload.is_active,
    )
    db.add(user)
    db.flush()

    record_audit_log(
        db,
        actor_id=actor.id,
        action="user.create",
        entity_type="user",
        entity_id=user.id,
        details={
            "email": user.email,
            "role": payload.role,
            "department_id": user.department_id,
            "is_active": user.is_active,
        },
    )

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ConflictError("An account with this email already exists.") from None

    created = _get_non_deleted_user(db, user.id)
    return to_admin_user_response(created)


def get_managed_user(db: Session, *, user_id: uuid.UUID) -> AdminUserResponse:
    """Fetch a single non-deleted user for admin inspection."""
    return to_admin_user_response(_get_non_deleted_user(db, user_id))


def update_managed_user(
    db: Session,
    *,
    actor: User,
    user_id: uuid.UUID,
    payload: AdminUserUpdateRequest,
) -> AdminUserResponse:
    """Update a user's role, department, or active status with self/last-admin guards."""
    target = _get_non_deleted_user(db, user_id)
    fields = payload.model_fields_set

    if "role" in fields:
        if payload.role is None:
            raise ValidationError("role cannot be null.")
        new_role_name = payload.role
    else:
        new_role_name = target.role.name

    if "is_active" in fields:
        if payload.is_active is None:
            raise ValidationError("is_active cannot be null.")
        new_is_active = payload.is_active
    else:
        new_is_active = target.is_active

    new_department_id = payload.department_id if "department_id" in fields else target.department_id

    if target.id == actor.id:
        if new_is_active is False:
            raise ForbiddenError("Administrators cannot deactivate themselves.")
        if new_role_name != "admin":
            raise ForbiddenError("Administrators cannot demote themselves.")

    if (
        target.role.name == "admin"
        and target.is_active
        and (new_role_name != "admin" or new_is_active is False)
        and _count_active_admins(db) <= 1
    ):
        raise ConflictError("Cannot demote or deactivate the last active administrator.")

    if new_role_name == "authority" and new_department_id is None:
        raise ValidationError("A department is required for authority users.")

    if new_department_id is not None and (
        new_department_id != target.department_id or new_role_name == "authority"
    ):
        _validate_department(
            db,
            new_department_id,
            require_active=(new_role_name == "authority"),
        )

    changes: dict[str, dict[str, Any]] = {}
    role_changed = new_role_name != target.role.name
    deactivated = target.is_active and not new_is_active

    if role_changed:
        new_role = db.scalar(select(Role).where(Role.name == new_role_name))
        if new_role is None:
            raise ServiceUnavailableError("System roles are not initialized.")
        changes["role"] = {"from": target.role.name, "to": new_role_name}
        target.role_id = new_role.id

    if new_department_id != target.department_id:
        changes["department_id"] = {
            "from": target.department_id,
            "to": new_department_id,
        }
        target.department_id = new_department_id

    if new_is_active != target.is_active:
        changes["is_active"] = {"from": target.is_active, "to": new_is_active}
        target.is_active = new_is_active

    now = datetime.now(UTC)
    if deactivated or role_changed:
        _revoke_all_user_refresh_tokens(db, target.id, now)

    record_audit_log(
        db,
        actor_id=actor.id,
        action="user.update",
        entity_type="user",
        entity_id=target.id,
        details={"changes": changes},
    )

    db.commit()
    db.expire(target)
    updated = _get_non_deleted_user(db, target.id)
    return to_admin_user_response(updated)


def soft_delete_user(
    db: Session,
    *,
    actor: User,
    user_id: uuid.UUID,
) -> None:
    """Soft-delete a user, revoke active tokens, and log the admin audit event."""
    target = _get_non_deleted_user(db, user_id)

    if target.id == actor.id:
        raise ForbiddenError("Administrators cannot delete themselves.")

    if target.role.name == "admin" and target.is_active and _count_active_admins(db) <= 1:
        raise ConflictError("Cannot delete the last active administrator.")

    now = datetime.now(UTC)
    target.is_active = False
    target.deleted_at = now
    _revoke_all_user_refresh_tokens(db, target.id, now)

    record_audit_log(
        db,
        actor_id=actor.id,
        action="user.delete",
        entity_type="user",
        entity_id=target.id,
        details={"email": target.email, "role": target.role.name},
    )
    db.commit()


def list_departments(
    db: Session,
    *,
    is_active: bool | None = None,
    search: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> PaginatedResponse[DepartmentResponse]:
    """Return paginated departments ordered by name."""
    conditions = []
    if is_active is not None:
        conditions.append(Department.is_active.is_(is_active))
    if search is not None and search.strip():
        conditions.append(Department.name.ilike(f"%{search.strip()}%"))

    total = int(db.scalar(select(func.count(Department.id)).where(*conditions)) or 0)
    rows = db.scalars(
        select(Department)
        .where(*conditions)
        .order_by(Department.name.asc(), Department.id.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    return PaginatedResponse(
        items=[DepartmentResponse.model_validate(row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


def create_department(
    db: Session,
    *,
    actor: User,
    payload: DepartmentCreateRequest,
) -> DepartmentResponse:
    """Create a department and record an audit log entry."""
    existing = db.scalar(
        select(Department).where(func.lower(Department.name) == payload.name.lower())
    )
    if existing is not None:
        raise ConflictError("A department with this name already exists.")

    dept = Department(name=payload.name, is_active=payload.is_active)
    db.add(dept)
    db.flush()

    record_audit_log(
        db,
        actor_id=actor.id,
        action="department.create",
        entity_type="department",
        entity_id=dept.id,
        details={"name": dept.name, "is_active": dept.is_active},
    )

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ConflictError("A department with this name already exists.") from None

    db.refresh(dept)
    return DepartmentResponse.model_validate(dept)


def update_department(
    db: Session,
    *,
    actor: User,
    department_id: uuid.UUID,
    payload: DepartmentUpdateRequest,
) -> DepartmentResponse:
    """Update a department's name or active status and write an audit log."""
    dept = db.scalar(select(Department).where(Department.id == department_id))
    if dept is None:
        raise NotFoundError("Department not found.")

    fields = payload.model_fields_set
    changes: dict[str, dict[str, Any]] = {}

    if "name" in fields:
        if payload.name is None:
            raise ValidationError("Department name cannot be null.")
        if payload.name.lower() != dept.name.lower():
            duplicate = db.scalar(
                select(Department).where(
                    func.lower(Department.name) == payload.name.lower(),
                    Department.id != dept.id,
                )
            )
            if duplicate is not None:
                raise ConflictError("A department with this name already exists.")
        if payload.name != dept.name:
            changes["name"] = {"from": dept.name, "to": payload.name}
            dept.name = payload.name

    if "is_active" in fields:
        if payload.is_active is None:
            raise ValidationError("is_active cannot be null.")
        if payload.is_active != dept.is_active:
            changes["is_active"] = {"from": dept.is_active, "to": payload.is_active}
            dept.is_active = payload.is_active

    record_audit_log(
        db,
        actor_id=actor.id,
        action="department.update",
        entity_type="department",
        entity_id=dept.id,
        details={"changes": changes},
    )

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ConflictError("A department with this name already exists.") from None

    db.refresh(dept)
    return DepartmentResponse.model_validate(dept)


def list_categories(
    db: Session,
    *,
    is_active: bool | None = None,
    page: int = 1,
    page_size: int = 20,
) -> PaginatedResponse[CategoryResponse]:
    """Return paginated hazard categories ordered by ID."""
    conditions = []
    if is_active is not None:
        conditions.append(HazardCategory.is_active.is_(is_active))

    total = int(db.scalar(select(func.count(HazardCategory.id)).where(*conditions)) or 0)
    rows = db.scalars(
        select(HazardCategory)
        .where(*conditions)
        .order_by(HazardCategory.id.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    return PaginatedResponse(
        items=[CategoryResponse.model_validate(row) for row in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


def update_category(
    db: Session,
    *,
    actor: User,
    category_id: int,
    payload: CategoryUpdateRequest,
) -> CategoryResponse:
    """Admin-only update of a hazard category with transactional audit logging."""
    category = db.scalar(select(HazardCategory).where(HazardCategory.id == category_id))
    if category is None:
        raise NotFoundError("Hazard category not found.")

    fields = payload.model_fields_set
    changes: dict[str, dict[str, Any]] = {}

    for attr in ("name", "description", "base_risk", "is_active", "ai_supported"):
        if attr not in fields:
            continue
        new_val = getattr(payload, attr)
        if attr in ("name", "base_risk", "is_active", "ai_supported") and new_val is None:
            raise ValidationError(f"{attr} cannot be null.")
        old_val = getattr(category, attr)
        if new_val != old_val:
            changes[attr] = {"from": old_val, "to": new_val}
            setattr(category, attr, new_val)

    record_audit_log(
        db,
        actor_id=actor.id,
        action="category.update",
        entity_type="hazard_category",
        entity_id=category.id,
        details={"code": category.code, "changes": changes},
    )
    db.commit()
    db.refresh(category)
    return CategoryResponse.model_validate(category)
