"""Tests for get_current_user and require_roles RBAC guards across all roles."""

from datetime import UTC, datetime

import pytest
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.deps import get_current_user, require_roles
from app.core.config import Settings
from app.core.security import create_access_token, hash_password
from app.database.session import get_db
from app.main import create_app
from app.models.auth import Department, Role, User
from app.seed import seed_database


def _build_rbac_client(app_settings: Settings, db_session: Session) -> TestClient:
    app = create_app(settings=app_settings)
    app.dependency_overrides[get_db] = lambda: db_session

    probe = APIRouter(prefix="/_rbac")

    @probe.get("/signed-in")
    def _signed_in(user: User = Depends(get_current_user)) -> dict[str, str]:
        return {"role": user.role.name}

    @probe.get("/citizen-only")
    def _citizen_only(user: User = Depends(require_roles("citizen"))) -> dict[str, str]:
        return {"role": user.role.name}

    @probe.get("/staff-only")
    def _staff_only(
        user: User = Depends(require_roles("authority", "admin")),
    ) -> dict[str, str]:
        return {"role": user.role.name}

    @probe.get("/admin-only")
    def _admin_only(user: User = Depends(require_roles("admin"))) -> dict[str, str]:
        return {"role": user.role.name}

    app.include_router(probe)
    return TestClient(app, base_url="https://testserver", raise_server_exceptions=False)


def _create_user_with_role(db_session: Session, role_name: str, email: str) -> User:
    role = db_session.scalar(select(Role).where(Role.name == role_name))
    assert role is not None
    department = None
    if role_name == "authority":
        department = Department(name="Public Works")
        db_session.add(department)
        db_session.flush()

    user = User(
        name=f"{role_name.title()} User",
        email=email,
        password_hash=hash_password("Password1"),
        role_id=role.id,
        department_id=department.id if department else None,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    return user


@pytest.mark.parametrize(
    ("role_name", "expected_statuses"),
    [
        (
            "citizen",
            {"/signed-in": 200, "/citizen-only": 200, "/staff-only": 403, "/admin-only": 403},
        ),
        (
            "authority",
            {"/signed-in": 200, "/citizen-only": 403, "/staff-only": 200, "/admin-only": 403},
        ),
        (
            "admin",
            {"/signed-in": 200, "/citizen-only": 403, "/staff-only": 200, "/admin-only": 200},
        ),
    ],
)
def test_rbac_401_vs_403_for_every_role(
    app_settings: Settings,
    db_session: Session,
    role_name: str,
    expected_statuses: dict[str, int],
) -> None:
    seed_database(db_session)
    user = _create_user_with_role(db_session, role_name, f"{role_name}@example.com")
    token, _ = create_access_token(
        subject=str(user.id),
        role=role_name,
        settings=app_settings,
    )

    with _build_rbac_client(app_settings, db_session) as test_client:
        # Unauthenticated always receives 401
        for path in expected_statuses:
            unauth = test_client.get(f"/_rbac{path}")
            assert unauth.status_code == 401
            assert unauth.json()["error"]["code"] == "UNAUTHORIZED"

        # Authenticated receives 200 or 403 depending on role
        headers = {"Authorization": f"Bearer {token}"}
        for path, expected_code in expected_statuses.items():
            resp = test_client.get(f"/_rbac{path}", headers=headers)
            assert resp.status_code == expected_code
            if expected_code == 403:
                assert resp.json()["error"]["code"] == "FORBIDDEN"


def test_get_current_user_loads_fresh_db_state_each_request(
    app_settings: Settings,
    db_session: Session,
) -> None:
    seed_database(db_session)
    user = _create_user_with_role(db_session, "authority", "freshcheck@example.com")
    token, _ = create_access_token(
        subject=str(user.id),
        role="authority",
        settings=app_settings,
    )
    headers = {"Authorization": f"Bearer {token}"}

    with _build_rbac_client(app_settings, db_session) as test_client:
        assert test_client.get("/_rbac/staff-only", headers=headers).status_code == 200

        # Deactivating user in DB immediately invalidates existing JWT on next request.
        user.is_active = False
        db_session.commit()
        assert test_client.get("/_rbac/staff-only", headers=headers).status_code == 401

        # Restoring active but marking deleted_at also returns 401.
        user.is_active = True
        user.deleted_at = datetime.now(UTC)
        db_session.commit()
        assert test_client.get("/_rbac/staff-only", headers=headers).status_code == 401
