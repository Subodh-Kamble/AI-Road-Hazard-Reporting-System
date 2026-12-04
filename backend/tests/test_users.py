"""Tests for self-service profile, password change, admin user management, guards, and audits."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import ConflictError
from app.core.security import create_access_token, hash_password
from app.models.auth import Department, RefreshToken, Role, User
from app.models.workflow import AuditLog
from app.schemas.user import AdminUserUpdateRequest
from app.seed import seed_database
from app.services.user_service import soft_delete_user, update_managed_user


def _make_user(
    db: Session,
    *,
    role_name: str,
    email: str,
    name: str | None = None,
    password: str = "Password1",
    department_id: uuid.UUID | None = None,
    is_active: bool = True,
) -> User:
    role = db.scalar(select(Role).where(Role.name == role_name))
    assert role is not None
    user = User(
        name=name or f"{role_name.title()} User",
        email=email,
        password_hash=hash_password(password),
        role_id=role.id,
        department_id=department_id,
        is_active=is_active,
    )
    db.add(user)
    db.commit()
    return user


def _auth_header(user: User, role_name: str, settings: Settings) -> dict[str, str]:
    token, _ = create_access_token(subject=str(user.id), role=role_name, settings=settings)
    return {"Authorization": f"Bearer {token}"}


def test_self_profile_get_and_patch(
    client: TestClient,
    db_session: Session,
    app_settings: Settings,
) -> None:
    seed_database(db_session)
    citizen = _make_user(db_session, role_name="citizen", email="me@example.com")
    headers = _auth_header(citizen, "citizen", app_settings)

    assert client.get("/api/v1/users/me").status_code == 401

    get_resp = client.get("/api/v1/users/me", headers=headers)
    assert get_resp.status_code == 200
    assert get_resp.json()["email"] == "me@example.com"

    patch_resp = client.patch(
        "/api/v1/users/me",
        headers=headers,
        json={"name": "Updated Citizen", "phone": "+919876500000"},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["name"] == "Updated Citizen"
    assert patch_resp.json()["phone"] == "+919876500000"

    # Extra fields such as role or email are rejected
    bad_patch = client.patch(
        "/api/v1/users/me",
        headers=headers,
        json={"role": "admin"},
    )
    assert bad_patch.status_code == 422


def test_change_own_password_revokes_refresh_tokens(
    client: TestClient,
    db_session: Session,
    app_settings: Settings,
) -> None:
    seed_database(db_session)
    _make_user(db_session, role_name="citizen", email="pwuser@example.com", password="OldPassword1")

    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": "pwuser@example.com", "password": "OldPassword1"},
    )
    assert login_resp.status_code == 200
    access_token = login_resp.json()["access_token"]
    refresh_cookie = login_resp.cookies["refresh_token"]
    headers = {"Authorization": f"Bearer {access_token}"}

    # Wrong current password -> 401
    wrong_resp = client.post(
        "/api/v1/users/me/password",
        headers=headers,
        json={"current_password": "WrongPassword1", "new_password": "NewPassword1"},
    )
    assert wrong_resp.status_code == 401

    # Valid change -> 204 and revokes refresh tokens
    ok_resp = client.post(
        "/api/v1/users/me/password",
        headers=headers,
        json={"current_password": "OldPassword1", "new_password": "NewPassword1"},
    )
    assert ok_resp.status_code == 204

    client.cookies.set("refresh_token", refresh_cookie)
    assert client.post("/api/v1/auth/refresh").status_code == 401
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": "pwuser@example.com", "password": "NewPassword1"},
        ).status_code
        == 200
    )


def test_admin_user_endpoints_enforce_role_permissions(
    client: TestClient,
    db_session: Session,
    app_settings: Settings,
) -> None:
    seed_database(db_session)
    dept = Department(name="Traffic Engineering")
    db_session.add(dept)
    db_session.commit()

    citizen = _make_user(db_session, role_name="citizen", email="c_perm@example.com")
    authority = _make_user(
        db_session,
        role_name="authority",
        email="a_perm@example.com",
        department_id=dept.id,
    )

    for user_obj, role_name in ((citizen, "citizen"), (authority, "authority")):
        headers = _auth_header(user_obj, role_name, app_settings)
        assert client.get("/api/v1/users", headers=headers).status_code == 403
        assert (
            client.post(
                "/api/v1/users",
                headers=headers,
                json={
                    "name": "Staff",
                    "email": "s@example.com",
                    "temporary_password": "Password1",
                    "role": "admin",
                },
            ).status_code
            == 403
        )
        assert client.get(f"/api/v1/users/{citizen.id}", headers=headers).status_code == 403
        assert (
            client.patch(
                f"/api/v1/users/{citizen.id}",
                headers=headers,
                json={"is_active": False},
            ).status_code
            == 403
        )
        assert client.delete(f"/api/v1/users/{citizen.id}", headers=headers).status_code == 403


def test_admin_create_user_requires_department_for_authority_and_audits(
    client: TestClient,
    db_session: Session,
    app_settings: Settings,
) -> None:
    seed_database(db_session)
    admin = _make_user(db_session, role_name="admin", email="admin1@example.com")
    active_dept = Department(name="Road Maintenance", is_active=True)
    inactive_dept = Department(name="Archived Dept", is_active=False)
    db_session.add_all([active_dept, inactive_dept])
    db_session.commit()

    headers = _auth_header(admin, "admin", app_settings)

    # Authority without department -> 422
    no_dept = client.post(
        "/api/v1/users",
        headers=headers,
        json={
            "name": "No Dept Officer",
            "email": "nodept@example.com",
            "temporary_password": "TempPassword1",
            "role": "authority",
        },
    )
    assert no_dept.status_code == 422

    # Authority with inactive department -> 422
    bad_dept = client.post(
        "/api/v1/users",
        headers=headers,
        json={
            "name": "Bad Dept Officer",
            "email": "baddept@example.com",
            "temporary_password": "TempPassword1",
            "role": "authority",
            "department_id": str(inactive_dept.id),
        },
    )
    assert bad_dept.status_code == 422

    # Valid authority user -> 201 + audit row without password/hash
    created_resp = client.post(
        "/api/v1/users",
        headers=headers,
        json={
            "name": "Field Officer",
            "email": "Officer@Example.com",
            "temporary_password": "TempPassword1",
            "role": "authority",
            "department_id": str(active_dept.id),
        },
    )
    assert created_resp.status_code == 201
    created = created_resp.json()
    assert created["email"] == "officer@example.com"
    assert created["role"] == "authority"
    assert created["department"]["id"] == str(active_dept.id)
    assert "temporary_password" not in created
    assert "password_hash" not in created

    audit = db_session.scalar(
        select(AuditLog).where(
            AuditLog.action == "user.create",
            AuditLog.entity_id == created["id"],
        )
    )
    assert audit is not None
    assert audit.actor_id == admin.id
    assert "TempPassword1" not in str(audit.details)
    assert "password" not in str(audit.details).lower()


def test_admin_list_users_filters_and_pagination(
    client: TestClient,
    db_session: Session,
    app_settings: Settings,
) -> None:
    seed_database(db_session)
    admin = _make_user(db_session, role_name="admin", email="admin_list@example.com", name="Admin")
    dept = Department(name="Drainage")
    db_session.add(dept)
    db_session.commit()

    _make_user(db_session, role_name="citizen", email="alpha@example.com", name="Alpha Citizen")
    _make_user(
        db_session,
        role_name="authority",
        email="bravo@example.com",
        name="Bravo Officer",
        department_id=dept.id,
        is_active=False,
    )
    _make_user(
        db_session,
        role_name="authority",
        email="charlie@example.com",
        name="Charlie Officer",
        department_id=dept.id,
        is_active=True,
    )

    headers = _auth_header(admin, "admin", app_settings)

    # Filter by role + active + department
    filtered = client.get(
        f"/api/v1/users?role=authority&active=true&department={dept.id}",
        headers=headers,
    )
    assert filtered.status_code == 200
    body = filtered.json()
    assert set(body.keys()) == {"items", "total", "page", "page_size"}
    assert body["total"] == 1
    assert body["items"][0]["email"] == "charlie@example.com"

    # Search + pagination
    paginated = client.get("/api/v1/users?search=Officer&page=1&page_size=1", headers=headers)
    assert paginated.status_code == 200
    p_body = paginated.json()
    assert p_body["total"] == 2
    assert len(p_body["items"]) == 1
    assert p_body["page"] == 1
    assert p_body["page_size"] == 1

    # page_size > 100 rejected
    assert client.get("/api/v1/users?page_size=101", headers=headers).status_code == 422


def test_admin_self_protection_and_last_admin_protection(
    client: TestClient,
    db_session: Session,
    app_settings: Settings,
) -> None:
    seed_database(db_session)
    sole_admin = _make_user(db_session, role_name="admin", email="sole@example.com")
    headers = _auth_header(sole_admin, "admin", app_settings)

    # Admin cannot deactivate, demote, or delete themselves
    assert (
        client.patch(
            f"/api/v1/users/{sole_admin.id}",
            headers=headers,
            json={"is_active": False},
        ).status_code
        == 403
    )
    assert (
        client.patch(
            f"/api/v1/users/{sole_admin.id}",
            headers=headers,
            json={"role": "citizen"},
        ).status_code
        == 403
    )
    assert client.delete(f"/api/v1/users/{sole_admin.id}", headers=headers).status_code == 403

    # Last active admin protection (another actor context cannot demote/deactivate/delete)
    ghost_actor = _make_user(
        db_session,
        role_name="admin",
        email="inactive_admin@example.com",
        is_active=False,
    )
    with pytest.raises(ConflictError):
        update_managed_user(
            db_session,
            actor=ghost_actor,
            user_id=sole_admin.id,
            payload=AdminUserUpdateRequest(role="citizen"),
        )
    with pytest.raises(ConflictError):
        update_managed_user(
            db_session,
            actor=ghost_actor,
            user_id=sole_admin.id,
            payload=AdminUserUpdateRequest(is_active=False),
        )
    with pytest.raises(ConflictError):
        soft_delete_user(db_session, actor=ghost_actor, user_id=sole_admin.id)


def test_deactivation_role_change_and_soft_delete_revoke_tokens_and_audit(
    client: TestClient,
    db_session: Session,
    app_settings: Settings,
) -> None:
    seed_database(db_session)
    admin = _make_user(db_session, role_name="admin", email="boss@example.com")
    dept = Department(name="Streetlights")
    db_session.add(dept)
    db_session.commit()

    _make_user(db_session, role_name="citizen", email="worker@example.com", password="Password1")
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": "worker@example.com", "password": "Password1"},
    )
    worker_id = login_resp.json()["user"]["id"]
    worker_refresh_1 = login_resp.cookies["refresh_token"]

    admin_headers = _auth_header(admin, "admin", app_settings)

    # Role change citizen -> authority revokes active refresh tokens and records audit log
    role_patch = client.patch(
        f"/api/v1/users/{worker_id}",
        headers=admin_headers,
        json={"role": "authority", "department_id": str(dept.id)},
    )
    assert role_patch.status_code == 200
    assert role_patch.json()["role"] == "authority"

    client.cookies.set("refresh_token", worker_refresh_1)
    assert client.post("/api/v1/auth/refresh").status_code == 401

    # Log in again, then deactivate -> revokes new refresh token
    client.cookies.clear()
    login_2 = client.post(
        "/api/v1/auth/login",
        json={"email": "worker@example.com", "password": "Password1"},
    )
    assert login_2.status_code == 200
    worker_refresh_2 = login_2.cookies["refresh_token"]

    deact = client.patch(
        f"/api/v1/users/{worker_id}",
        headers=admin_headers,
        json={"is_active": False},
    )
    assert deact.status_code == 200
    assert deact.json()["is_active"] is False

    client.cookies.set("refresh_token", worker_refresh_2)
    assert client.post("/api/v1/auth/refresh").status_code == 401

    # Soft delete -> 204, hidden from GET /users/{id}, audit row recorded
    del_resp = client.delete(f"/api/v1/users/{worker_id}", headers=admin_headers)
    assert del_resp.status_code == 204
    assert client.get(f"/api/v1/users/{worker_id}", headers=admin_headers).status_code == 404

    audits = db_session.scalars(
        select(AuditLog).where(AuditLog.entity_id == worker_id)
    ).all()
    actions = {a.action for a in audits}
    assert {"user.update", "user.delete"}.issubset(actions)

    active_tokens = db_session.scalars(
        select(RefreshToken).where(
            RefreshToken.user_id == uuid.UUID(worker_id),
            RefreshToken.revoked_at.is_(None),
        )
    ).all()
    assert active_tokens == []
