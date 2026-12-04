"""Hazard category listing (signed in) and management (admin only) endpoints."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.v1.deps import get_current_user, require_roles
from app.database.session import get_db
from app.models.auth import User
from app.schemas.common import PaginatedResponse
from app.schemas.user import CategoryResponse, CategoryUpdateRequest
from app.services.user_service import list_categories, update_category

router = APIRouter(prefix="/categories", tags=["categories"])


@router.get(
    "",
    response_model=PaginatedResponse[CategoryResponse],
    summary="List hazard categories (signed in)",
)
def get_categories(
    is_active: bool | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    _current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PaginatedResponse[CategoryResponse]:
    """Return paginated hazard categories for any signed-in user."""
    return list_categories(db, is_active=is_active, page=page, page_size=page_size)


@router.patch(
    "/{category_id}",
    response_model=CategoryResponse,
    summary="Update hazard category (admin only)",
)
def admin_update_category(
    category_id: int,
    payload: CategoryUpdateRequest,
    admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> CategoryResponse:
    """Update hazard category attributes with transactional audit logging."""
    return update_category(db, actor=admin, category_id=category_id, payload=payload)
