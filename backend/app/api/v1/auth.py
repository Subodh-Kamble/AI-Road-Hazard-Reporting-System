"""Authentication API endpoints (registration, login, refresh, logout, password reset)."""

from fastapi import APIRouter, Cookie, Depends, Request, Response, status
from sqlalchemy.orm import Session

from app.api.v1.deps import get_current_user
from app.core.config import Settings, get_settings
from app.core.rate_limit import enforce_auth_rate_limit
from app.database.session import get_db
from app.models.auth import User
from app.schemas.auth import (
    ForgotPasswordRequest,
    LoginRequest,
    MessageResponse,
    RegisterRequest,
    ResetPasswordRequest,
    TokenResponse,
    UserResponse,
)
from app.services.auth_service import (
    authenticate_and_issue_tokens,
    refresh_access_token,
    register_citizen,
    request_password_reset,
    reset_password_with_token,
    revoke_refresh_token,
    to_user_response,
)

router = APIRouter(prefix="/auth", tags=["auth"])

REFRESH_COOKIE_NAME = "refresh_token"
REFRESH_COOKIE_PATH = "/api/v1/auth"
FORGOT_PASSWORD_MESSAGE = (
    "If an account with that email exists, a password reset link has been sent."
)


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _set_refresh_cookie(response: Response, raw_token: str, settings: Settings) -> None:
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=raw_token,
        max_age=settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400,
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=settings.APP_ENV != "development",
    )


def _clear_refresh_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=settings.APP_ENV != "development",
    )


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new citizen account",
)
def register(
    payload: RegisterRequest,
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> UserResponse:
    """Create a citizen account; extra fields or role overrides are rejected."""
    enforce_auth_rate_limit(
        scope="register",
        client_ip=_client_ip(request),
        email=payload.email,
        settings=settings,
    )
    return register_citizen(db, payload)


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Sign in with email and password",
)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> TokenResponse:
    """Authenticate user, return access JWT, and set httpOnly refresh cookie."""
    enforce_auth_rate_limit(
        scope="login",
        client_ip=_client_ip(request),
        email=payload.email,
        settings=settings,
    )
    token_response, raw_refresh = authenticate_and_issue_tokens(
        db,
        payload,
        settings=settings,
    )
    _set_refresh_cookie(response, raw_refresh, settings)
    return token_response


@router.post(
    "/refresh",
    response_model=TokenResponse,
    summary="Rotate refresh cookie and issue a new access token",
)
def refresh(
    response: Response,
    refresh_token: str | None = Cookie(default=None, alias=REFRESH_COOKIE_NAME),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> TokenResponse:
    """Validate and rotate the httpOnly refresh cookie, returning a fresh access JWT."""
    token_response, new_refresh = refresh_access_token(
        db,
        refresh_token,
        settings=settings,
    )
    _set_refresh_cookie(response, new_refresh, settings)
    return token_response


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke refresh token and clear auth cookie",
)
def logout(
    response: Response,
    refresh_token: str | None = Cookie(default=None, alias=REFRESH_COOKIE_NAME),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> None:
    """Revoke the refresh token server-side and clear the refresh cookie."""
    revoke_refresh_token(db, refresh_token)
    _clear_refresh_cookie(response, settings)


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Get the currently authenticated user",
)
def read_me(current_user: User = Depends(get_current_user)) -> UserResponse:
    """Return profile details for the authenticated user."""
    return to_user_response(current_user)


@router.post(
    "/password/forgot",
    response_model=MessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Request a password reset email",
)
def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> MessageResponse:
    """Always return 202 with an identical message to prevent account enumeration."""
    enforce_auth_rate_limit(
        scope="forgot",
        client_ip=_client_ip(request),
        email=payload.email,
        settings=settings,
    )
    request_password_reset(db, payload, settings=settings)
    return MessageResponse(message=FORGOT_PASSWORD_MESSAGE)


@router.post(
    "/password/reset",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Reset password using a single-use reset token",
)
def reset_password(
    payload: ResetPasswordRequest,
    db: Session = Depends(get_db),
) -> Response:
    """Validate single-use reset token, update password, and revoke all refresh tokens."""
    reset_password_with_token(db, payload)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
