"""Tests for hazard report submission, validation, rollback cleanup, visibility, and edits."""

import uuid
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.api.v1.deps import get_background_session_factory
from app.core.config import Settings
from app.core.security import create_access_token, hash_password
from app.database.session import get_db
from app.main import create_app
from app.models.auth import Department, Role, User
from app.models.hazard import HazardCategory, HazardReport, ReportImage
from app.models.workflow import AuthorityAssignment, ReportStatusHistory
from app.seed import seed_database
from app.services import status_service


def _png_bytes(width: int = 400, height: int = 360) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (width, height), (30, 100, 180)).save(buf, format="PNG")
    return buf.getvalue()


def _make_user(
    db: Session,
    *,
    role_name: str,
    email: str,
    department_id: uuid.UUID | None = None,
) -> User:
    role = db.scalar(select(Role).where(Role.name == role_name))
    assert role is not None
    user = User(
        name=f"{role_name.title()} User",
        email=email,
        password_hash=hash_password("Password1"),
        role_id=role.id,
        department_id=department_id,
        is_active=True,
    )
    db.add(user)
    db.commit()
    return user


def _headers(user: User, role_name: str, settings: Settings) -> dict[str, str]:
    token, _ = create_access_token(subject=str(user.id), role=role_name, settings=settings)
    return {"Authorization": f"Bearer {token}"}


def _report_client(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
    *,
    max_per_24h: int = 10,
) -> tuple[TestClient, Settings]:
    cfg = app_settings.model_copy(
        update={
            "UPLOAD_DIR": str(tmp_path),
            "REPORT_SUBMISSIONS_PER_24H": max_per_24h,
        }
    )
    app = create_app(settings=cfg)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_background_session_factory] = lambda: sessionmaker(
        bind=db_session.get_bind(),
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    return TestClient(app, base_url="https://testserver", raise_server_exceptions=False), cfg


def test_submit_report_success_persists_postgis_images_and_history(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
) -> None:
    seed_database(db_session)
    citizen = _make_user(db_session, role_name="citizen", email="rep_ok@example.com")
    category = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert category is not None

    test_client, cfg = _report_client(app_settings, db_session, tmp_path)
    headers = _headers(citizen, "citizen", cfg)

    with test_client:
        resp = test_client.post(
            "/api/v1/reports",
            headers=headers,
            data={
                "category_id": str(category.id),
                "description": "Large pothole near college gate causing traffic slowdown.",
                "latitude": "18.5204",
                "longitude": "73.8567",
                "location_source": "gps",
                "location_accuracy_m": "8.5",
                "address_text": "Sinhagad Road, Pune",
            },
            files=[
                ("images", ("p1.png", _png_bytes(), "image/png")),
                ("images", ("p2.png", _png_bytes(350, 350), "image/png")),
            ],
        )

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["category"]["code"] == "pothole"
    assert body["status"] == "submitted"
    assert body["is_mine"] is True
    assert abs(body["latitude"] - 18.5204) < 1e-5
    assert abs(body["longitude"] - 73.8567) < 1e-5
    assert len(body["images"]) == 2
    assert body["images"][0]["url"].startswith(f"/api/v1/reports/{body['id']}/images/")

    # Confirm initial status history row was created in the same transaction
    history = db_session.scalars(
        select(ReportStatusHistory).where(ReportStatusHistory.report_id == uuid.UUID(body["id"]))
    ).all()
    assert len(history) == 1
    assert history[0].from_status is None
    assert history[0].to_status == "submitted"

    # Confirm files exist inside tmp_path
    db_images = db_session.scalars(
        select(ReportImage).where(ReportImage.report_id == uuid.UUID(body["id"]))
    ).all()
    assert len(db_images) == 2
    for img in db_images:
        assert (tmp_path / img.storage_key).is_file()


def test_submit_report_validation_failures_and_role_guard(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
) -> None:
    seed_database(db_session)
    citizen = _make_user(db_session, role_name="citizen", email="val_cit@example.com")
    admin = _make_user(db_session, role_name="admin", email="val_admin@example.com")
    active_cat = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    inactive_cat = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "other"))
    assert active_cat is not None and inactive_cat is not None
    inactive_cat.is_active = False
    db_session.commit()

    test_client, cfg = _report_client(app_settings, db_session, tmp_path)
    cit_headers = _headers(citizen, "citizen", cfg)
    admin_headers = _headers(admin, "admin", cfg)

    base_data = {
        "category_id": str(active_cat.id),
        "description": "Valid hazard description with enough characters.",
        "latitude": "18.5204",
        "longitude": "73.8567",
        "location_source": "manual",
    }

    with test_client:
        # Unauthenticated -> 401; Admin -> 403
        assert (
            test_client.post(
                "/api/v1/reports",
                data=base_data,
                files=[("images", ("a.png", _png_bytes(), "image/png"))],
            ).status_code
            == 401
        )
        assert (
            test_client.post(
                "/api/v1/reports",
                headers=admin_headers,
                data=base_data,
                files=[("images", ("a.png", _png_bytes(), "image/png"))],
            ).status_code
            == 403
        )

        # Invalid latitude, longitude, short description, negative accuracy, inactive category
        for overrides, expected_status in [
            ({"latitude": "91.0"}, 422),
            ({"longitude": "-181.0"}, 422),
            ({"description": "too short"}, 422),
            ({"location_source": "drone"}, 422),
            ({"location_accuracy_m": "-1.0"}, 422),
            ({"category_id": str(inactive_cat.id)}, 422),
            ({"category_id": "999999"}, 404),
        ]:
            resp = test_client.post(
                "/api/v1/reports",
                headers=cit_headers,
                data={**base_data, **overrides},
                files=[("images", ("a.png", _png_bytes(), "image/png"))],
            )
            assert resp.status_code == expected_status

        # 4 images rejected (>3)
        resp_4_imgs = test_client.post(
            "/api/v1/reports",
            headers=cit_headers,
            data=base_data,
            files=[("images", (f"{i}.png", _png_bytes(), "image/png")) for i in range(4)],
        )
        assert resp_4_imgs.status_code == 422

        # 2nd image invalid -> 1st image must be cleaned up (zero orphan files)
        resp_partial = test_client.post(
            "/api/v1/reports",
            headers=cit_headers,
            data=base_data,
            files=[
                ("images", ("good.png", _png_bytes(), "image/png")),
                ("images", ("bad.png", _png_bytes(100, 100), "image/png")),
            ],
        )
        assert resp_partial.status_code == 422
        assert list(tmp_path.rglob("*.png")) == []


def test_submit_report_rollback_cleans_up_files(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_database(db_session)
    citizen = _make_user(db_session, role_name="citizen", email="roll@example.com")
    cat = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert cat is not None

    test_client, cfg = _report_client(app_settings, db_session, tmp_path)
    headers = _headers(citizen, "citizen", cfg)
    data = {
        "category_id": str(cat.id),
        "description": "Deep waterlogging across both lanes of the intersection.",
        "latitude": "18.5204",
        "longitude": "73.8567",
        "location_source": "gps",
    }

    # Simulate DB flush failure -> 500 and zero orphan files left in tmp_path
    def _boom_flush(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("Simulated DB flush failure")

    monkeypatch.setattr(db_session, "flush", _boom_flush)
    with test_client:
        fail_resp = test_client.post(
            "/api/v1/reports",
            headers=headers,
            data=data,
            files=[("images", ("a.png", _png_bytes(), "image/png"))],
        )
    assert fail_resp.status_code == 500
    assert list(tmp_path.rglob("*.png")) == []


def test_submit_report_respects_24h_limit(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
) -> None:
    seed_database(db_session)
    citizen = _make_user(db_session, role_name="citizen", email="limit24h@example.com")
    cat = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert cat is not None

    test_client, cfg = _report_client(app_settings, db_session, tmp_path, max_per_24h=2)
    headers = _headers(citizen, "citizen", cfg)
    data = {
        "category_id": str(cat.id),
        "description": "Deep waterlogging across both lanes of the intersection.",
        "latitude": "18.5204",
        "longitude": "73.8567",
        "location_source": "gps",
    }

    with test_client:
        for _ in range(2):
            ok = test_client.post(
                "/api/v1/reports",
                headers=headers,
                data=data,
                files=[("images", ("a.png", _png_bytes(), "image/png"))],
            )
            assert ok.status_code == 201

        limited = test_client.post(
            "/api/v1/reports",
            headers=headers,
            data=data,
            files=[("images", ("a.png", _png_bytes(), "image/png"))],
        )
        assert limited.status_code == 429
        assert limited.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"


def test_visibility_matrix_mine_and_authorized_image_stream(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
) -> None:
    seed_database(db_session)
    dept_a = Department(name="Dept A")
    dept_b = Department(name="Dept B")
    db_session.add_all([dept_a, dept_b])
    db_session.commit()

    owner = _make_user(db_session, role_name="citizen", email="owner_vis@example.com")
    other_citizen = _make_user(db_session, role_name="citizen", email="other_vis@example.com")
    auth_assigned = _make_user(
        db_session,
        role_name="authority",
        email="auth_a@example.com",
        department_id=dept_a.id,
    )
    auth_other = _make_user(
        db_session,
        role_name="authority",
        email="auth_b@example.com",
        department_id=dept_b.id,
    )
    admin = _make_user(db_session, role_name="admin", email="admin_vis@example.com")
    cat = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert cat is not None

    test_client, cfg = _report_client(app_settings, db_session, tmp_path)
    owner_h = _headers(owner, "citizen", cfg)
    other_h = _headers(other_citizen, "citizen", cfg)
    auth_a_h = _headers(auth_assigned, "authority", cfg)
    auth_b_h = _headers(auth_other, "authority", cfg)
    admin_h = _headers(admin, "admin", cfg)

    with test_client:
        create_1 = test_client.post(
            "/api/v1/reports",
            headers=owner_h,
            data={
                "category_id": str(cat.id),
                "description": "Broken streetlight on dark service road.",
                "latitude": "18.5204",
                "longitude": "73.8567",
                "location_source": "gps",
            },
            files=[("images", ("a.png", _png_bytes(), "image/png"))],
        )
        assert create_1.status_code == 201
        r1 = create_1.json()
        r1_id = r1["id"]
        img_url = r1["images"][0]["url"]

        # GET /reports/mine pagination and filtering
        mine_resp = test_client.get("/api/v1/reports/mine?status=submitted", headers=owner_h)
        assert mine_resp.status_code == 200
        assert mine_resp.json()["total"] == 1
        assert mine_resp.json()["items"][0]["id"] == r1_id

        # Unassigned authority cannot view unassigned report
        assert test_client.get(f"/api/v1/reports/{r1_id}", headers=auth_a_h).status_code == 403
        assert test_client.get(img_url, headers=auth_a_h).status_code == 403

        # Other citizen CAN view non-rejected, non-deleted report (without reporter identity)
        other_view = test_client.get(f"/api/v1/reports/{r1_id}", headers=other_h)
        assert other_view.status_code == 200
        assert other_view.json()["is_mine"] is False
        assert "user_id" not in other_view.json()
        other_hist = test_client.get(f"/api/v1/reports/{r1_id}/history", headers=other_h)
        assert other_hist.status_code == 200
        assert other_hist.json()[0]["changed_by"] is None
        assert test_client.get(img_url, headers=other_h).status_code == 200

        # Assign report to dept_a (no specific user) -> auth_assigned sees it, auth_other gets 403
        db_session.add(
            AuthorityAssignment(
                report_id=uuid.UUID(r1_id),
                department_id=dept_a.id,
                assignee_id=None,
                assigned_by=admin.id,
                is_active=True,
            )
        )
        db_session.commit()
        assert test_client.get(f"/api/v1/reports/{r1_id}", headers=auth_a_h).status_code == 200
        assert test_client.get(img_url, headers=auth_a_h).status_code == 200
        assert test_client.get(f"/api/v1/reports/{r1_id}", headers=auth_b_h).status_code == 403

        # Transition report to rejected -> owner and admin see it; other citizen gets 403
        report_obj = db_session.get(HazardReport, uuid.UUID(r1_id))
        assert report_obj is not None
        status_service.transition(report_obj, "under_review", admin, "Checking")
        status_service.transition(report_obj, "rejected", admin, "Not a road hazard")

        assert test_client.get(f"/api/v1/reports/{r1_id}", headers=owner_h).status_code == 200
        assert test_client.get(f"/api/v1/reports/{r1_id}", headers=admin_h).status_code == 200
        assert test_client.get(f"/api/v1/reports/{r1_id}", headers=other_h).status_code == 403
        assert test_client.get(img_url, headers=other_h).status_code == 403


def test_edit_and_delete_locks_and_history_order(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
) -> None:
    seed_database(db_session)
    owner = _make_user(db_session, role_name="citizen", email="edit_own@example.com")
    other = _make_user(db_session, role_name="citizen", email="edit_other@example.com")
    admin = _make_user(db_session, role_name="admin", email="edit_admin@example.com")
    cat1 = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    cat2 = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "waterlogging"))
    assert cat1 is not None and cat2 is not None

    test_client, cfg = _report_client(app_settings, db_session, tmp_path)
    owner_h = _headers(owner, "citizen", cfg)
    other_h = _headers(other, "citizen", cfg)

    with test_client:
        r_submit = test_client.post(
            "/api/v1/reports",
            headers=owner_h,
            data={
                "category_id": str(cat1.id),
                "description": "Original pothole description text.",
                "latitude": "18.5204",
                "longitude": "73.8567",
                "location_source": "manual",
            },
            files=[("images", ("a.png", _png_bytes(), "image/png"))],
        ).json()
        rid = r_submit["id"]

        # Non-owner cannot edit or delete
        assert (
            test_client.patch(
                f"/api/v1/reports/{rid}",
                headers=other_h,
                json={"description": "Tampered description text here."},
            ).status_code
            == 403
        )
        assert test_client.delete(f"/api/v1/reports/{rid}", headers=other_h).status_code == 403

        # Owner can edit while submitted
        patched = test_client.patch(
            f"/api/v1/reports/{rid}",
            headers=owner_h,
            json={
                "description": "Updated waterlogging description text.",
                "category_id": cat2.id,
                "address_text": "FC Road, Pune",
            },
        )
        assert patched.status_code == 200
        assert patched.json()["category"]["code"] == "waterlogging"
        assert patched.json()["address_text"] == "FC Road, Pune"

        # Transition submitted -> under_review -> verified: owner edit & delete locked (409)
        report_obj = db_session.get(HazardReport, uuid.UUID(rid))
        assert report_obj is not None
        status_service.transition(report_obj, "under_review", admin, "Triaging report")
        status_service.transition(report_obj, "verified", admin, "Confirmed hazard")

        assert (
            test_client.patch(
                f"/api/v1/reports/{rid}",
                headers=owner_h,
                json={"description": "Attempted edit after triage."},
            ).status_code
            == 409
        )
        assert test_client.delete(f"/api/v1/reports/{rid}", headers=owner_h).status_code == 409

        # History ordered chronologically
        hist_resp = test_client.get(f"/api/v1/reports/{rid}/history", headers=owner_h)
        assert hist_resp.status_code == 200
        transitions = [(item["from_status"], item["to_status"]) for item in hist_resp.json()]
        assert transitions == [
            (None, "submitted"),
            ("submitted", "under_review"),
            ("under_review", "verified"),
        ]

        # Owner soft-deletes a second submitted report
        r2 = test_client.post(
            "/api/v1/reports",
            headers=owner_h,
            data={
                "category_id": str(cat1.id),
                "description": "Second report to test soft deletion.",
                "latitude": "18.5210",
                "longitude": "73.8570",
                "location_source": "gps",
            },
            files=[("images", ("b.png", _png_bytes(), "image/png"))],
        ).json()
        assert test_client.delete(f"/api/v1/reports/{r2['id']}", headers=owner_h).status_code == 204
        assert test_client.get(f"/api/v1/reports/{r2['id']}", headers=owner_h).status_code == 404
        assert test_client.get(f"/api/v1/reports/{r2['id']}", headers=other_h).status_code == 404
        assert (
            test_client.get(f"/api/v1/reports/{r2['id']}", headers=_headers(admin, "admin", cfg))
            .status_code
            == 200
        )
