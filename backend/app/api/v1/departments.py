"""Admin department management endpoints."""

import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.v1.deps import require_roles
from app.database.session import get_db
from app.models.auth import User
from app.schemas.common import PaginatedResponse
from app.schemas.user import (
    DepartmentCreateRequest,
    DepartmentResponse,
    DepartmentUpdateRequest,
)
from app.services.user_service import (
    create_department,
    list_departments,
    update_department,
)

router = APIRouter(prefix="/departments", tags=["departments"])


@router.get(
    "",
    response_model=PaginatedResponse[DepartmentResponse],
    summary="List departments (admin only)",
)
def admin_list_departments(
    is_active: bool | None = Query(default=None),
    search: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> PaginatedResponse[DepartmentResponse]:
    """Return paginated departments."""
    return list_departments(
        db,
        is_active=is_active,
        search=search,
        page=page,
        page_size=page_size,
    )


@router.post(
    "",
    response_model=DepartmentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create department (admin only)",
)
def admin_create_department(
    payload: DepartmentCreateRequest,
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> DepartmentResponse:
    """Create a municipal/road authority department."""
    return create_department(db, actor=admin, payload=payload)


@router.patch(
    "/{department_id}",
    response_model=DepartmentResponse,
    summary="Update department (admin only)",
)
def admin_update_department(
    department_id: uuid.UUID,
    payload: DepartmentUpdateRequest,
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> DepartmentResponse:
    """Update a department's name or active status."""
    return update_department(db, actor=admin, department_id=department_id, payload=payload)
