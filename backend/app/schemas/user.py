"""Pydantic v2 schemas for user profiles, admin user management, departments, and categories."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.schemas.auth import (
    DepartmentSummary,
    normalize_email,
    validate_password_strength,
)


def _clean_required_text(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be blank.")
    return cleaned


class UserProfileUpdateRequest(BaseModel):
    """Self-service profile update payload (name and phone only)."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=150)
    phone: str | None = Field(default=None, max_length=30)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _clean_required_text(value, "Name")

    @field_validator("phone")
    @classmethod
    def clean_phone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class PasswordChangeRequest(BaseModel):
    """Self-service password change payload."""

    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def check_new_password(cls, value: str) -> str:
        return validate_password_strength(value)


class AdminUserCreateRequest(BaseModel):
    """Admin-only user provisioning payload for authority or admin accounts."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=150)
    email: EmailStr
    temporary_password: str = Field(..., min_length=8, max_length=128)
    phone: str | None = Field(default=None, max_length=30)
    role: Literal["authority", "admin"]
    department_id: uuid.UUID | None = None
    is_active: bool = True

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        return _clean_required_text(value, "Name")

    @field_validator("email")
    @classmethod
    def clean_email(cls, value: EmailStr) -> str:
        return normalize_email(str(value))

    @field_validator("temporary_password")
    @classmethod
    def check_temp_password(cls, value: str) -> str:
        return validate_password_strength(value)

    @field_validator("phone")
    @classmethod
    def clean_phone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def validate_department_for_authority(self) -> "AdminUserCreateRequest":
        if self.role == "authority" and self.department_id is None:
            raise ValueError("department_id is required for authority users.")
        return self


class AdminUserUpdateRequest(BaseModel):
    """Admin-only update payload for user role, department, and active flag."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["citizen", "authority", "admin"] | None = None
    department_id: uuid.UUID | None = None
    is_active: bool | None = None


class AdminUserResponse(BaseModel):
    """Detailed user record returned on admin endpoints (never exposes password hashes)."""

    id: uuid.UUID
    name: str
    email: str
    phone: str | None = None
    role: str
    department: DepartmentSummary | None = None
    is_active: bool
    deleted_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class DepartmentCreateRequest(BaseModel):
    """Admin-only department creation payload."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=150)
    is_active: bool = True

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        return _clean_required_text(value, "Department name")


class DepartmentUpdateRequest(BaseModel):
    """Admin-only department update payload."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=150)
    is_active: bool | None = None

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _clean_required_text(value, "Department name")


class DepartmentResponse(BaseModel):
    """Department representation returned by admin endpoints."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class CategoryResponse(BaseModel):
    """Hazard category representation."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    description: str | None = None
    base_risk: Decimal
    ai_supported: bool
    is_active: bool
    created_at: datetime
    updated_at: datetime


class CategoryUpdateRequest(BaseModel):
    """Admin-only hazard category update payload."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = None
    base_risk: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("1"))
    is_active: bool | None = None
    ai_supported: bool | None = None

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _clean_required_text(value, "Category name")
