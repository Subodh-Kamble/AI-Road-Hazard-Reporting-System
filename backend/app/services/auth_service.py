"""Authentication, token lifecycle, password reset, and admin provisioning services."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.core.config import Settings, get_settings
from app.core.exceptions import (
    ConflictError,
    ServiceUnavailableError,
    UnauthorizedError,
    ValidationError,
)
from app.core.security import (
    create_access_token,
    generate_opaque_token,
    get_dummy_password_hash,
    hash_password,
    hash_token,
    verify_password,
)
from app.models.auth import PasswordResetToken, RefreshToken, Role, User
from app.schemas.auth import (
    DepartmentSummary,
    ForgotPasswordRequest,
    LoginRequest,
    RegisterRequest,
    ResetPasswordRequest,
    TokenResponse,
    UserResponse,
    normalize_email,
    validate_password_strength,
)
from app.services.email_service import send_password_reset_email


def to_user_response(user: User) -> UserResponse:
    """Map an ORM User (with loaded role and optional department) to UserResponse."""
    dept = (
        DepartmentSummary.model_validate(user.department)
        if user.department is not None
        else None
    )
    return UserResponse(
        id=user.id,
        name=user.name,
        email=user.email,
        phone=user.phone,
        role=user.role.name,
        department=dept,
    )


def _get_user_by_email(db: Session, email: str) -> User | None:
    """Fetch a user by case-insensitive email with role and department eagerly loaded."""
    return db.scalar(
        select(User)
        .options(joinedload(User.role), joinedload(User.department))
        .where(func.lower(User.email) == email.strip().lower())
    )


def _issue_session_tokens(
    db: Session,
    user: User,
    settings: Settings,
) -> tuple[TokenResponse, str]:
    """Create a fresh persisted refresh token and signed access JWT for a user."""
    now = datetime.now(UTC)
    raw_refresh = generate_opaque_token()
    refresh_row = RefreshToken(
        user_id=user.id,
        token_hash=hash_token(raw_refresh),
        expires_at=now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
    )
    db.add(refresh_row)
    db.commit()

    access_token, expires_in = create_access_token(
        subject=str(user.id),
        role=user.role.name,
        settings=settings,
    )
    return (
        TokenResponse(
            access_token=access_token,
            token_type="bearer",
            expires_in=expires_in,
            user=to_user_response(user),
        ),
        raw_refresh,
    )


def register_citizen(db: Session, payload: RegisterRequest) -> UserResponse:
    """Register a new citizen account; never allows assigning elevated roles."""
    citizen_role = db.scalar(select(Role).where(Role.name == "citizen"))
    if citizen_role is None:
        raise ServiceUnavailableError("System roles are not initialized.")

    existing = _get_user_by_email(db, payload.email)
    if existing is not None:
        raise ConflictError("An account with this email already exists.")

    user = User(
        name=payload.name,
        email=payload.email,
        phone=payload.phone,
        password_hash=hash_password(payload.password),
        role_id=citizen_role.id,
        is_active=True,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ConflictError("An account with this email already exists.") from None

    created = _get_user_by_email(db, payload.email)
    assert created is not None
    return to_user_response(created)


def authenticate_and_issue_tokens(
    db: Session,
    payload: LoginRequest,
    *,
    settings: Settings | None = None,
) -> tuple[TokenResponse, str]:
    """Authenticate credentials and return (TokenResponse, raw_refresh_token)."""
    resolved = settings or get_settings()
    user = _get_user_by_email(db, payload.email)
    if user is None:
        verify_password(payload.password, get_dummy_password_hash())
        raise UnauthorizedError("Invalid email or password.")

    password_valid = verify_password(payload.password, user.password_hash)
    if not password_valid or not user.is_active or user.deleted_at is not None:
        raise UnauthorizedError("Invalid email or password.")

    return _issue_session_tokens(db, user, resolved)


def refresh_access_token(
    db: Session,
    raw_refresh_token: str | None,
    *,
    settings: Settings | None = None,
) -> tuple[TokenResponse, str]:
    """Rotate a valid refresh token or revoke all user tokens on reuse detection."""
    resolved = settings or get_settings()
    if not raw_refresh_token:
        raise UnauthorizedError("Refresh token is missing.")

    token_hash = hash_token(raw_refresh_token)
    token_record = db.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == token_hash)
    )
    if token_record is None:
        raise UnauthorizedError("Invalid refresh token.")

    now = datetime.now(UTC)

    if token_record.revoked_at is not None:
        # Reuse of a revoked token indicates possible theft: revoke all active sessions.
        db.execute(
            update(RefreshToken)
            .where(
                RefreshToken.user_id == token_record.user_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        db.commit()
        raise UnauthorizedError("Refresh token has already been used or revoked.")

    if token_record.expires_at <= now:
        token_record.revoked_at = now
        db.commit()
        raise UnauthorizedError("Refresh token has expired.")

    user = db.scalar(
        select(User)
        .options(joinedload(User.role), joinedload(User.department))
        .where(User.id == token_record.user_id)
    )
    if user is None or not user.is_active or user.deleted_at is not None:
        token_record.revoked_at = now
        db.commit()
        raise UnauthorizedError("User account is inactive.")

    token_record.revoked_at = now
    return _issue_session_tokens(db, user, resolved)


def revoke_refresh_token(db: Session, raw_refresh_token: str | None) -> None:
    """Revoke the provided refresh token if it exists and is still active."""
    if not raw_refresh_token:
        return
    token_hash = hash_token(raw_refresh_token)
    token_record = db.scalar(
        select(RefreshToken).where(
            RefreshToken.token_hash == token_hash,
            RefreshToken.revoked_at.is_(None),
        )
    )
    if token_record is not None:
        token_record.revoked_at = datetime.now(UTC)
        db.commit()


def request_password_reset(
    db: Session,
    payload: ForgotPasswordRequest,
    *,
    settings: Settings | None = None,
) -> None:
    """Create a single-use password reset token and trigger delivery if account is active."""
    resolved = settings or get_settings()
    user = _get_user_by_email(db, payload.email)
    if user is None or not user.is_active or user.deleted_at is not None:
        return

    now = datetime.now(UTC)
    raw_token = generate_opaque_token()
    reset_record = PasswordResetToken(
        user_id=user.id,
        token_hash=hash_token(raw_token),
        expires_at=now + timedelta(minutes=resolved.PASSWORD_RESET_TOKEN_EXPIRE_MINUTES),
    )
    db.add(reset_record)
    db.commit()

    reset_url = f"{resolved.FRONTEND_URL.rstrip('/')}/reset-password?token={raw_token}"
    send_password_reset_email(to_email=user.email, reset_url=reset_url, settings=resolved)


def reset_password_with_token(db: Session, payload: ResetPasswordRequest) -> None:
    """Consume a single-use reset token, update password, and revoke all refresh tokens."""
    token_hash = hash_token(payload.token)
    reset_record = db.scalar(
        select(PasswordResetToken).where(PasswordResetToken.token_hash == token_hash)
    )
    now = datetime.now(UTC)
    if (
        reset_record is None
        or reset_record.used_at is not None
        or reset_record.expires_at <= now
    ):
        raise ValidationError(
            "Invalid or expired password reset token.",
            code="INVALID_RESET_TOKEN",
        )

    user = db.scalar(select(User).where(User.id == reset_record.user_id))
    if user is None or not user.is_active or user.deleted_at is not None:
        raise UnauthorizedError("User account is inactive.")

    user.password_hash = hash_password(payload.new_password)
    reset_record.used_at = now
    db.execute(
        update(RefreshToken)
        .where(
            RefreshToken.user_id == user.id,
            RefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    db.commit()


def create_admin_user(
    db: Session,
    *,
    name: str,
    email: str,
    password: str,
) -> UserResponse:
    """Create an administrator account for CLI provisioning."""
    cleaned_name = name.strip()
    if not cleaned_name:
        raise ValidationError("Name must not be blank.")
    cleaned_email = normalize_email(email)
    validate_password_strength(password)

    admin_role = db.scalar(select(Role).where(Role.name == "admin"))
    if admin_role is None:
        raise ServiceUnavailableError("System roles are not initialized. Run seed first.")

    if _get_user_by_email(db, cleaned_email) is not None:
        raise ConflictError("An account with this email already exists.")

    admin = User(
        name=cleaned_name,
        email=cleaned_email,
        password_hash=hash_password(password),
        role_id=admin_role.id,
        is_active=True,
    )
    db.add(admin)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ConflictError("An account with this email already exists.") from None

    created = _get_user_by_email(db, cleaned_email)
    assert created is not None
    return to_user_response(created)
