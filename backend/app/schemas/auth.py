"""Pydantic v2 schemas for authentication, tokens, and password reset."""

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


def validate_password_strength(value: str) -> str:
    """Validate password length (8-128) and presence of at least one letter and one digit."""
    if len(value) < 8 or len(value) > 128:
        raise ValueError("Password must be between 8 and 128 characters long.")
    if not any(ch.isalpha() for ch in value):
        raise ValueError("Password must contain at least one letter.")
    if not any(ch.isdigit() for ch in value):
        raise ValueError("Password must contain at least one digit.")
    return value


def normalize_email(value: str) -> str:
    """Trim whitespace and lowercase an email address."""
    return value.strip().lower()


class RegisterRequest(BaseModel):
    """Citizen self-registration request body (rejects unexpected fields)."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=150)
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    phone: str | None = Field(default=None, max_length=30)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        """Strip and reject whitespace-only names."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Name must not be blank.")
        return cleaned

    @field_validator("email")
    @classmethod
    def clean_email(cls, value: EmailStr) -> str:
        """Lowercase normalized email."""
        return normalize_email(str(value))

    @field_validator("password")
    @classmethod
    def check_password(cls, value: str) -> str:
        """Enforce password complexity."""
        return validate_password_strength(value)

    @field_validator("phone")
    @classmethod
    def clean_phone(cls, value: str | None) -> str | None:
        """Normalize blank phone strings to None."""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class LoginRequest(BaseModel):
    """Email + password login request body."""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def clean_email(cls, value: EmailStr) -> str:
        """Lowercase normalized email."""
        return normalize_email(str(value))


class ForgotPasswordRequest(BaseModel):
    """Password reset request payload."""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr

    @field_validator("email")
    @classmethod
    def clean_email(cls, value: EmailStr) -> str:
        """Lowercase normalized email."""
        return normalize_email(str(value))


class ResetPasswordRequest(BaseModel):
    """Password reset confirmation payload."""

    model_config = ConfigDict(extra="forbid")

    token: str = Field(..., min_length=1, max_length=512)
    new_password: str = Field(..., min_length=8, max_length=128)

    @field_validator("token")
    @classmethod
    def clean_token(cls, value: str) -> str:
        """Reject blank reset tokens."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Reset token must not be blank.")
        return cleaned

    @field_validator("new_password")
    @classmethod
    def check_new_password(cls, value: str) -> str:
        """Enforce password complexity on reset."""
        return validate_password_strength(value)


class DepartmentSummary(BaseModel):
    """Minimal department representation embedded in user responses."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str


class UserResponse(BaseModel):
    """Public user profile returned by auth endpoints (never exposes secrets)."""

    id: uuid.UUID
    name: str
    email: str
    phone: str | None = None
    role: str
    department: DepartmentSummary | None = None


class TokenResponse(BaseModel):
    """Access token response paired with authenticated user details."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: UserResponse


class MessageResponse(BaseModel):
    """Generic confirmation message response."""

    message: str
