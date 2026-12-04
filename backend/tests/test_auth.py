"""Tests for authentication, cookies, refresh rotation/reuse, password reset, rate limit, CLI."""

import logging
from collections.abc import Generator
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import cli
from app.core.config import Settings
from app.core.security import hash_password, hash_token
from app.database.session import get_db
from app.main import create_app
from app.models.auth import PasswordResetToken, RefreshToken, Role, User
from app.seed import seed_database


def _seed_roles(db_session: Session) -> None:
    seed_database(db_session)


def _register_citizen(
    client: TestClient,
    *,
    name: str = "Asha Citizen",
    email: str = "Asha@Example.com",
    password: str = "RoadSafe123",
    phone: str | None = "+919876543210",
) -> dict[str, object]:
    resp = client.post(
        "/api/v1/auth/register",
        json={
            "name": name,
            "email": email,
            "password": password,
            "phone": phone,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_register_success_and_lowercases_email(client: TestClient, db_session: Session) -> None:
    _seed_roles(db_session)
    data = _register_citizen(client, email="  Citizen.One@Example.COM ")
    assert data["email"] == "citizen.one@example.com"
    assert data["role"] == "citizen"
    assert data["department"] is None
    assert "password" not in data
    assert "password_hash" not in data


def test_register_duplicate_email_returns_409(client: TestClient, db_session: Session) -> None:
    _seed_roles(db_session)
    _register_citizen(client, email="dup@example.com")

    resp = client.post(
        "/api/v1/auth/register",
        json={"name": "Second", "email": "DUP@example.com", "password": "Password1"},
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "CONFLICT"


@pytest.mark.parametrize(
    "bad_password",
    [
        "short1",
        "onlyletters",
        "1234567890",
        "a" * 127 + "1" + "b",  # 129 chars
    ],
)
def test_register_rejects_weak_password(
    client: TestClient,
    db_session: Session,
    bad_password: str,
) -> None:
    _seed_roles(db_session)
    resp = client.post(
        "/api/v1/auth/register",
        json={"name": "Weak", "email": "weak@example.com", "password": bad_password},
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize(
    "extra_payload",
    [
        {"role": "admin"},
        {"role_id": 3},
        {"is_active": False},
    ],
)
def test_register_rejects_role_injection_and_extra_fields(
    client: TestClient,
    db_session: Session,
    extra_payload: dict[str, object],
) -> None:
    _seed_roles(db_session)
    payload: dict[str, object] = {
        "name": "Sneaky",
        "email": "sneaky@example.com",
        "password": "Password1",
        **extra_payload,
    }
    resp = client.post("/api/v1/auth/register", json=payload)
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


def test_login_success_jwt_claims_and_cookie_flags(
    client: TestClient,
    db_session: Session,
    app_settings: Settings,
) -> None:
    _seed_roles(db_session)
    _register_citizen(client, email="login@example.com", password="Password1")

    resp = client.post(
        "/api/v1/auth/login",
        json={"email": "LOGIN@example.com", "password": "Password1"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 900
    assert body["user"]["email"] == "login@example.com"
    assert body["user"]["role"] == "citizen"

    claims = jwt.decode(
        body["access_token"],
        app_settings.SECRET_KEY,
        algorithms=[app_settings.JWT_ALGORITHM],
    )
    assert claims["sub"] == body["user"]["id"]
    assert claims["role"] == "citizen"
    assert claims["exp"] - claims["iat"] == 900

    set_cookie = resp.headers["set-cookie"]
    assert "refresh_token=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "Path=/api/v1/auth" in set_cookie
    assert "SameSite=lax" in set_cookie
    assert "Secure" in set_cookie  # APP_ENV="test" (outside development)

    me = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {body['access_token']}"},
    )
    assert me.status_code == 200
    assert me.json()["email"] == "login@example.com"


def test_login_cookie_not_secure_in_development(
    app_settings: Settings,
    db_session: Session,
) -> None:
    _seed_roles(db_session)
    dev_settings = app_settings.model_copy(update={"APP_ENV": "development"})
    app = create_app(settings=dev_settings)
    app.dependency_overrides[get_db] = lambda: db_session

    with TestClient(app, base_url="http://testserver") as dev_client:
        _register_citizen(dev_client, email="dev@example.com", password="Password1")
        resp = dev_client.post(
            "/api/v1/auth/login",
            json={"email": "dev@example.com", "password": "Password1"},
        )
    assert resp.status_code == 200
    assert "Secure" not in resp.headers["set-cookie"]


def test_login_same_error_for_unknown_email_and_wrong_password(
    client: TestClient,
    db_session: Session,
) -> None:
    _seed_roles(db_session)
    _register_citizen(client, email="known@example.com", password="Password1")

    wrong_pw = client.post(
        "/api/v1/auth/login",
        json={"email": "known@example.com", "password": "WrongPassword1"},
    )
    unknown_email = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": "WrongPassword1"},
    )
    assert wrong_pw.status_code == 401
    assert unknown_email.status_code == 401
    assert wrong_pw.json()["error"]["code"] == unknown_email.json()["error"]["code"]
    assert wrong_pw.json()["error"]["message"] == unknown_email.json()["error"]["message"]


def test_expired_and_tampered_jwt_rejected(
    client: TestClient,
    db_session: Session,
    app_settings: Settings,
) -> None:
    _seed_roles(db_session)
    user_data = _register_citizen(client, email="jwt@example.com", password="Password1")
    now = datetime.now(UTC)
    expired_token = jwt.encode(
        {
            "sub": user_data["id"],
            "role": "citizen",
            "iat": int((now - timedelta(minutes=30)).timestamp()),
            "exp": int((now - timedelta(minutes=15)).timestamp()),
        },
        app_settings.SECRET_KEY,
        algorithm=app_settings.JWT_ALGORITHM,
    )
    resp_expired = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {expired_token}"},
    )
    assert resp_expired.status_code == 401

    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": "jwt@example.com", "password": "Password1"},
    )
    valid_token = login_resp.json()["access_token"]
    tampered_token = valid_token[:-4] + "ABCD"
    resp_tampered = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {tampered_token}"},
    )
    assert resp_tampered.status_code == 401


def test_refresh_rotation_and_reuse_revokes_all_sessions(
    client: TestClient,
    db_session: Session,
) -> None:
    _seed_roles(db_session)
    _register_citizen(client, email="rotate@example.com", password="Password1")

    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": "rotate@example.com", "password": "Password1"},
    )
    first_cookie = login_resp.cookies["refresh_token"]

    # Rotate once: succeeds and issues a brand-new refresh cookie.
    refresh_resp = client.post("/api/v1/auth/refresh")
    assert refresh_resp.status_code == 200
    second_cookie = refresh_resp.cookies["refresh_token"]
    assert second_cookie != first_cookie

    # Reuse the already-rotated (revoked) first cookie -> 401 AND revokes all tokens for user.
    client.cookies.set("refresh_token", first_cookie)
    reuse_resp = client.post("/api/v1/auth/refresh")
    assert reuse_resp.status_code == 401

    # Even the valid second cookie is now revoked because reuse was detected.
    client.cookies.set("refresh_token", second_cookie)
    blocked_second = client.post("/api/v1/auth/refresh")
    assert blocked_second.status_code == 401

    user = db_session.scalar(select(User).where(User.email == "rotate@example.com"))
    assert user is not None
    active_tokens = db_session.scalars(
        select(RefreshToken).where(
            RefreshToken.user_id == user.id,
            RefreshToken.revoked_at.is_(None),
        )
    ).all()
    assert active_tokens == []


def test_logout_revokes_token_and_clears_cookie(
    client: TestClient,
    db_session: Session,
) -> None:
    _seed_roles(db_session)
    _register_citizen(client, email="logout@example.com", password="Password1")
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": "logout@example.com", "password": "Password1"},
    )
    raw_cookie = login_resp.cookies["refresh_token"]

    logout_resp = client.post("/api/v1/auth/logout")
    assert logout_resp.status_code == 204
    assert "Max-Age=0" in logout_resp.headers["set-cookie"]

    # Subsequent refresh with the logged-out token fails.
    client.cookies.set("refresh_token", raw_cookie)
    after_logout = client.post("/api/v1/auth/refresh")
    assert after_logout.status_code == 401


def test_inactive_and_soft_deleted_users_cannot_login_or_refresh(
    client: TestClient,
    db_session: Session,
) -> None:
    _seed_roles(db_session)
    _register_citizen(client, email="status@example.com", password="Password1")
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": "status@example.com", "password": "Password1"},
    )
    access_token = login_resp.json()["access_token"]
    refresh_cookie = login_resp.cookies["refresh_token"]

    user = db_session.scalar(select(User).where(User.email == "status@example.com"))
    assert user is not None

    # Deactivate user
    user.is_active = False
    db_session.commit()

    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": "status@example.com", "password": "Password1"},
        ).status_code
        == 401
    )
    client.cookies.set("refresh_token", refresh_cookie)
    assert client.post("/api/v1/auth/refresh").status_code == 401
    assert (
        client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {access_token}"},
        ).status_code
        == 401
    )

    # Re-activate but soft-delete user
    user.is_active = True
    user.deleted_at = datetime.now(UTC)
    db_session.commit()

    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": "status@example.com", "password": "Password1"},
        ).status_code
        == 401
    )
    assert (
        client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {access_token}"},
        ).status_code
        == 401
    )


def test_forgot_password_dev_logs_link_and_prod_without_smtp_fails_safely(
    app_settings: Settings,
    db_session: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _seed_roles(db_session)
    citizen_role = db_session.scalar(select(Role).where(Role.name == "citizen"))
    assert citizen_role is not None
    db_session.add(
        User(
            name="Reset User",
            email="reset@example.com",
            password_hash=hash_password("Password1"),
            role_id=citizen_role.id,
        )
    )
    db_session.commit()

    dev_settings = app_settings.model_copy(update={"APP_ENV": "development"})
    dev_app = create_app(settings=dev_settings)
    dev_app.dependency_overrides[get_db] = lambda: db_session
    with caplog.at_level(logging.INFO), TestClient(dev_app) as dev_client:
        resp_known = dev_client.post(
            "/api/v1/auth/password/forgot",
            json={"email": "reset@example.com"},
        )
        resp_unknown = dev_client.post(
            "/api/v1/auth/password/forgot",
            json={"email": "missing@example.com"},
        )
    assert resp_known.status_code == 202
    assert resp_unknown.status_code == 202
    assert resp_known.json() == resp_unknown.json()
    assert "/reset-password?token=" in caplog.text

    caplog.clear()
    prod_settings = app_settings.model_copy(
        update={"APP_ENV": "production", "SMTP_HOST": None, "SMTP_FROM_EMAIL": None}
    )
    prod_app = create_app(settings=prod_settings)
    prod_app.dependency_overrides[get_db] = lambda: db_session
    with caplog.at_level(logging.WARNING), TestClient(
        prod_app, base_url="https://testserver"
    ) as prod_client:
        prod_resp = prod_client.post(
            "/api/v1/auth/password/forgot",
            json={"email": "reset@example.com"},
        )
    assert prod_resp.status_code == 202
    assert prod_resp.json() == resp_known.json()
    assert "token=" not in caplog.text
    assert "SMTP is not configured" in caplog.text


def test_password_reset_single_use_expiry_and_revokes_refresh_tokens(
    client: TestClient,
    db_session: Session,
) -> None:
    _seed_roles(db_session)
    _register_citizen(client, email="pwreset@example.com", password="OldPassword1")
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": "pwreset@example.com", "password": "OldPassword1"},
    )
    old_refresh_cookie = login_resp.cookies["refresh_token"]

    user = db_session.scalar(select(User).where(User.email == "pwreset@example.com"))
    assert user is not None

    # Expired token is rejected
    expired_raw = "expired-reset-token-value"
    db_session.add(
        PasswordResetToken(
            user_id=user.id,
            token_hash=hash_token(expired_raw),
            expires_at=datetime.now(UTC) - timedelta(minutes=1),
        )
    )
    # Valid token
    valid_raw = "valid-reset-token-value"
    db_session.add(
        PasswordResetToken(
            user_id=user.id,
            token_hash=hash_token(valid_raw),
            expires_at=datetime.now(UTC) + timedelta(minutes=30),
        )
    )
    db_session.commit()

    assert (
        client.post(
            "/api/v1/auth/password/reset",
            json={"token": expired_raw, "new_password": "NewPassword1"},
        ).status_code
        == 422
    )

    reset_resp = client.post(
        "/api/v1/auth/password/reset",
        json={"token": valid_raw, "new_password": "NewPassword1"},
    )
    assert reset_resp.status_code == 204

    # Single use: second attempt with the same token fails
    second_attempt = client.post(
        "/api/v1/auth/password/reset",
        json={"token": valid_raw, "new_password": "AnotherPassword1"},
    )
    assert second_attempt.status_code == 422

    # All refresh tokens were revoked on password reset
    client.cookies.set("refresh_token", old_refresh_cookie)
    assert client.post("/api/v1/auth/refresh").status_code == 401

    # New password logs in; old password fails
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": "pwreset@example.com", "password": "OldPassword1"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": "pwreset@example.com", "password": "NewPassword1"},
        ).status_code
        == 200
    )


def test_rate_limit_for_login_register_and_forgot(
    app_settings: Settings,
    db_session: Session,
) -> None:
    _seed_roles(db_session)
    limited_settings = app_settings.model_copy(update={"RATE_LIMIT_AUTH_PER_MINUTE": 2})
    app = create_app(settings=limited_settings)
    app.dependency_overrides[get_db] = lambda: db_session

    with TestClient(app, base_url="https://testserver") as test_client:
        # Register: 2 allowed, 3rd returns 429 in standard error envelope
        assert (
            test_client.post(
                "/api/v1/auth/register",
                json={"name": "U1", "email": "u1@example.com", "password": "Password1"},
            ).status_code
            == 201
        )
        assert (
            test_client.post(
                "/api/v1/auth/register",
                json={"name": "U2", "email": "u2@example.com", "password": "Password1"},
            ).status_code
            == 201
        )
        reg_429 = test_client.post(
            "/api/v1/auth/register",
            json={"name": "U3", "email": "u3@example.com", "password": "Password1"},
        )
        assert reg_429.status_code == 429
        assert reg_429.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
        assert reg_429.json()["error"]["request_id"] == reg_429.headers["X-Request-ID"]

        # Login: 2 allowed, 3rd returns 429
        for _ in range(2):
            test_client.post(
                "/api/v1/auth/login",
                json={"email": "u1@example.com", "password": "WrongPassword1"},
            )
        login_429 = test_client.post(
            "/api/v1/auth/login",
            json={"email": "u1@example.com", "password": "WrongPassword1"},
        )
        assert login_429.status_code == 429
        assert login_429.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"

        # Forgot password: 2 allowed, 3rd returns 429
        for _ in range(2):
            test_client.post(
                "/api/v1/auth/password/forgot",
                json={"email": "u1@example.com"},
            )
        forgot_429 = test_client.post(
            "/api/v1/auth/password/forgot",
            json={"email": "u1@example.com"},
        )
        assert forgot_429.status_code == 429
        assert forgot_429.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"


def test_cli_create_admin_prompts_without_echo(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_roles(db_session)

    def _session_factory() -> Generator[Session, None, None]:
        class _SessionCtx:
            def __enter__(self) -> Session:
                return db_session

            def __exit__(self, *_args: object) -> None:
                return None

        return _SessionCtx()  # type: ignore[return-value]

    monkeypatch.setattr(cli, "get_session_factory", lambda: _session_factory)
    inputs = iter(["Root Admin", "Admin.User@Example.com"])
    passwords = iter(["AdminPass123", "AdminPass123"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    monkeypatch.setattr(cli.getpass, "getpass", lambda _prompt="": next(passwords))

    exit_code = cli.main(["create-admin"])
    assert exit_code == 0

    created = db_session.scalar(select(User).where(User.email == "admin.user@example.com"))
    assert created is not None
    assert created.role.name == "admin"
    assert created.is_active is True
