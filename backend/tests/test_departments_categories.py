"""Tests for departments and hazard categories endpoints, permissions, pagination, and audits."""

from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import create_access_token, hash_password
from app.models.auth import Department, Role, User
from app.models.hazard import HazardCategory
from app.models.workflow import AuditLog
from app.seed import seed_database


def _make_user(db: Session, role_name: str, email: str) -> User:
    role = db.scalar(select(Role).where(Role.name == role_name))
    assert role is not None
    user = User(
        name=f"{role_name.title()} User",
        email=email,
        password_hash=hash_password("Password1"),
        role_id=role.id,
        is_active=True,
    )
    db.add(user)
    db.commit()
    return user


def _headers(user: User, role_name: str, settings: Settings) -> dict[str, str]:
    token, _ = create_access_token(subject=str(user.id), role=role_name, settings=settings)
    return {"Authorization": f"Bearer {token}"}


def test_departments_permissions_crud_pagination_and_audit(
    client: TestClient,
    db_session: Session,
    app_settings: Settings,
) -> None:
    seed_database(db_session)
    citizen = _make_user(db_session, "citizen", "dept_cit@example.com")
    authority = _make_user(db_session, "authority", "dept_auth@example.com")
    admin = _make_user(db_session, "admin", "dept_admin@example.com")

    # Unauthenticated -> 401
    assert client.get("/api/v1/departments").status_code == 401

    # Citizen & Authority -> 403
    for user_obj, role_name in ((citizen, "citizen"), (authority, "authority")):
        h = _headers(user_obj, role_name, app_settings)
        assert client.get("/api/v1/departments", headers=h).status_code == 403
        assert (
            client.post("/api/v1/departments", headers=h, json={"name": "Roads"}).status_code
            == 403
        )

    admin_headers = _headers(admin, "admin", app_settings)

    # Create departments -> 201 + audit
    r1 = client.post("/api/v1/departments", headers=admin_headers, json={"name": "Roads Division"})
    assert r1.status_code == 201
    dept_id = r1.json()["id"]

    # Duplicate name (case-insensitive) -> 409
    dup = client.post(
        "/api/v1/departments",
        headers=admin_headers,
        json={"name": "roads division"},
    )
    assert dup.status_code == 409

    r2 = client.post(
        "/api/v1/departments",
        headers=admin_headers,
        json={"name": "Water & Drainage", "is_active": False},
    )
    assert r2.status_code == 201

    # Paginated list + filters
    list_resp = client.get("/api/v1/departments?page=1&page_size=1", headers=admin_headers)
    assert list_resp.status_code == 200
    body = list_resp.json()
    assert set(body.keys()) == {"items", "total", "page", "page_size"}
    assert body["total"] == 2
    assert len(body["items"]) == 1

    active_only = client.get("/api/v1/departments?is_active=true", headers=admin_headers)
    assert active_only.status_code == 200
    assert active_only.json()["total"] == 1

    # Update department -> 200 + audit
    patch_resp = client.patch(
        f"/api/v1/departments/{dept_id}",
        headers=admin_headers,
        json={"name": "Highways Division", "is_active": False},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["name"] == "Highways Division"
    assert patch_resp.json()["is_active"] is False

    # Audit log rows present
    audits = db_session.scalars(
        select(AuditLog).where(
            AuditLog.entity_type == "department",
            AuditLog.entity_id == dept_id,
        )
    ).all()
    assert {a.action for a in audits} == {"department.create", "department.update"}
    assert db_session.scalar(select(Department).where(Department.id == dept_id)) is not None


def test_categories_signed_in_list_and_admin_patch_with_audit(
    client: TestClient,
    db_session: Session,
    app_settings: Settings,
) -> None:
    seed_database(db_session)
    citizen = _make_user(db_session, "citizen", "cat_cit@example.com")
    authority = _make_user(db_session, "authority", "cat_auth@example.com")
    admin = _make_user(db_session, "admin", "cat_admin@example.com")

    # Unauthenticated -> 401
    assert client.get("/api/v1/categories").status_code == 401

    # Signed-in citizen & authority can GET /categories (paginated), cannot PATCH
    for user_obj, role_name in ((citizen, "citizen"), (authority, "authority")):
        h = _headers(user_obj, role_name, app_settings)
        list_resp = client.get("/api/v1/categories?page=1&page_size=5", headers=h)
        assert list_resp.status_code == 200
        body = list_resp.json()
        assert set(body.keys()) == {"items", "total", "page", "page_size"}
        assert body["total"] == 7
        assert len(body["items"]) == 5

        first_id = body["items"][0]["id"]
        assert (
            client.patch(
                f"/api/v1/categories/{first_id}",
                headers=h,
                json={"ai_supported": True},
            ).status_code
            == 403
        )

    admin_headers = _headers(admin, "admin", app_settings)
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    patch_resp = client.patch(
        f"/api/v1/categories/{pothole.id}",
        headers=admin_headers,
        json={
            "name": "Deep Pothole",
            "description": "Updated description",
            "base_risk": "0.850",
            "ai_supported": True,
            "is_active": False,
        },
    )
    assert patch_resp.status_code == 200
    updated = patch_resp.json()
    assert updated["name"] == "Deep Pothole"
    assert updated["description"] == "Updated description"
    assert Decimal(str(updated["base_risk"])) == Decimal("0.850")
    assert updated["ai_supported"] is True
    assert updated["is_active"] is False

    # Invalid base_risk (>1) rejected with 422
    assert (
        client.patch(
            f"/api/v1/categories/{pothole.id}",
            headers=admin_headers,
            json={"base_risk": "1.2"},
        ).status_code
        == 422
    )

    audit = db_session.scalar(
        select(AuditLog).where(
            AuditLog.action == "category.update",
            AuditLog.entity_id == str(pothole.id),
        )
    )
    assert audit is not None
    assert audit.actor_id == admin.id
    assert audit.details is not None
    assert audit.details["code"] == "pothole"
