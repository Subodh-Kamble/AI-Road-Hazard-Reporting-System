"""Tests for B12 timelines, audit log views, authority activity, redaction, and B03-B11 coverage."""

import uuid
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from geoalchemy2 import WKTElement
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.api.v1.deps import get_background_session_factory
from app.core.config import Settings
from app.core.security import create_access_token, hash_password
from app.database.session import get_db
from app.main import create_app
from app.models.auth import Department, Role, User
from app.models.hazard import HazardCategory, HazardReport
from app.models.verification import DuplicateMatch
from app.models.workflow import AuditLog
from app.seed import seed_database
from app.services import audit_service


def _make_user(
    db: Session,
    *,
    role_name: str,
    email: str,
    name: str,
    department_id: uuid.UUID | None = None,
) -> User:
    role = db.scalar(select(Role).where(Role.name == role_name))
    assert role is not None
    user = User(
        name=name,
        email=email,
        password_hash=hash_password("Password1"),
        role_id=role.id,
        department_id=department_id,
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _headers(user: User, role_name: str, settings: Settings) -> dict[str, str]:
    token, _ = create_access_token(subject=str(user.id), role=role_name, settings=settings)
    return {"Authorization": f"Bearer {token}"}


def _client(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
) -> tuple[TestClient, Settings]:
    cfg = app_settings.model_copy(update={"UPLOAD_DIR": str(tmp_path)})
    app = create_app(settings=cfg)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_background_session_factory] = lambda: sessionmaker(
        bind=db_session.get_bind(),
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    return TestClient(app), cfg


def _png_bytes() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (360, 360), (70, 110, 160)).save(buf, format="PNG")
    return buf.getvalue()


def test_timeline_role_visibility_rejection_and_resolution_notes(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
) -> None:
    seed_database(db_session)
    dept = Department(name="Road Maintenance")
    db_session.add(dept)
    db_session.commit()

    owner = _make_user(
        db_session, role_name="citizen", email="tl_owner@example.com", name="Owner Citizen"
    )
    other = _make_user(
        db_session, role_name="citizen", email="tl_other@example.com", name="Other Citizen"
    )
    auth_user = _make_user(
        db_session,
        role_name="authority",
        email="tl_auth@example.com",
        name="Field Engineer",
        department_id=dept.id,
    )
    other_auth = _make_user(
        db_session, role_name="authority", email="tl_auth2@example.com", name="Other Authority"
    )
    admin = _make_user(
        db_session, role_name="admin", email="tl_admin@example.com", name="Chief Admin"
    )
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    client, cfg = _client(app_settings, db_session, tmp_path)
    owner_h = _headers(owner, "citizen", cfg)
    other_h = _headers(other, "citizen", cfg)
    auth_h = _headers(auth_user, "authority", cfg)
    other_auth_h = _headers(other_auth, "authority", cfg)
    adm_h = _headers(admin, "admin", cfg)

    with client:
        rep = client.post(
            "/api/v1/reports",
            headers=owner_h,
            data={
                "category_id": str(pothole.id),
                "description": "Large pothole near crossing causing slow traffic.",
                "latitude": "18.5204",
                "longitude": "73.8567",
                "location_source": "gps",
            },
            files=[("images", ("tl.png", _png_bytes(), "image/png"))],
        )
        assert rep.status_code == 201
        rid = rep.json()["id"]

        # Reject -> owner sees rejection reason, other citizen gets 403
        client.post(
            f"/api/v1/reports/{rid}/status",
            headers=adm_h,
            json={"to_status": "under_review", "remarks": "Checking photo"},
        ).raise_for_status()
        client.post(
            f"/api/v1/reports/{rid}/status",
            headers=adm_h,
            json={"to_status": "rejected", "remarks": "Unclear photo outside road area"},
        ).raise_for_status()

        assert client.get(f"/api/v1/reports/{rid}/timeline", headers=other_h).status_code == 403
        rej_owner_tl = client.get(f"/api/v1/reports/{rid}/timeline", headers=owner_h)
        assert rej_owner_tl.status_code == 200
        assert rej_owner_tl.json()[-1]["to_status"] == "rejected"
        assert rej_owner_tl.json()[-1]["remarks"] == "Unclear photo outside road area"
        assert all(item["actor_name"] is None for item in rej_owner_tl.json())

        # Reopen -> verify -> assign -> start -> resolve
        client.post(
            f"/api/v1/reports/{rid}/status",
            headers=adm_h,
            json={"to_status": "under_review", "remarks": "Reopened after appeal"},
        ).raise_for_status()
        client.post(
            f"/api/v1/reports/{rid}/status",
            headers=adm_h,
            json={"to_status": "verified", "remarks": "Confirmed valid hazard"},
        ).raise_for_status()
        client.post(
            f"/api/v1/reports/{rid}/assignments",
            headers=adm_h,
            json={"department_id": str(dept.id), "assignee_id": str(auth_user.id)},
        ).raise_for_status()
        client.post(
            f"/api/v1/authority/reports/{rid}/start",
            headers=auth_h,
            json={"remarks": "Crew dispatched"},
        ).raise_for_status()
        client.post(
            f"/api/v1/authority/reports/{rid}/resolve",
            headers=auth_h,
            json={"resolution_notes": "Pothole asphalt patched and compacted."},
        ).raise_for_status()

        # Unassigned authority still denied (403); assigned authority sees timeline w/o PII
        assert (
            client.get(f"/api/v1/reports/{rid}/timeline", headers=other_auth_h).status_code == 403
        )
        assert client.get(f"/api/v1/reports/{rid}/timeline", headers=auth_h).status_code == 200

        # Owner sees resolution notes + actor role/department, but NEVER actor_name
        owner_tl = client.get(f"/api/v1/reports/{rid}/timeline", headers=owner_h).json()
        assert owner_tl[-1]["to_status"] == "resolved"
        assert owner_tl[-1]["remarks"] == "Pothole asphalt patched and compacted."
        assert owner_tl[-1]["actor_role"] == "authority"
        assert owner_tl[-1]["actor_department"] == "Road Maintenance"
        assert all(item["actor_name"] is None for item in owner_tl)

        # Other citizen on non-rejected report also gets timeline without actor names
        other_tl = client.get(f"/api/v1/reports/{rid}/timeline", headers=other_h)
        assert other_tl.status_code == 200
        assert all(item["actor_name"] is None for item in other_tl.json())

        # Admin sees full actor names across all timeline steps
        admin_tl = client.get(f"/api/v1/reports/{rid}/timeline", headers=adm_h).json()
        assert admin_tl[0]["actor_name"] == "Owner Citizen"
        assert admin_tl[1]["actor_name"] == "Chief Admin"
        assert admin_tl[-1]["actor_name"] == "Field Engineer"


def test_audit_logs_filters_redaction_read_only_and_authority_activity(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
) -> None:
    seed_database(db_session)
    dept = Department(name="Traffic Engineering")
    db_session.add(dept)
    db_session.commit()

    citizen = _make_user(
        db_session, role_name="citizen", email="aud_cit@example.com", name="Cit User"
    )
    auth_1 = _make_user(
        db_session,
        role_name="authority",
        email="aud_auth1@example.com",
        name="Auth One",
        department_id=dept.id,
    )
    admin = _make_user(
        db_session, role_name="admin", email="aud_adm@example.com", name="Aud Admin"
    )
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    # Insert an audit entry containing sensitive keys to verify write + read redaction
    audit_service.record_audit_log(
        db_session,
        actor_id=admin.id,
        action="user.create",
        entity_type="user",
        entity_id=auth_1.id,
        details={
            "email": "aud_auth1@example.com",
            "password": "leaked",
            "temporary_password": "secret",
            "nested": {"access_token": "tok123", "custom_api_key": "xyz", "ok": "kept"},
        },
    )
    # Also insert a raw unredacted AuditLog row to verify read-time sanitization
    db_session.add(
        AuditLog(
            actor_id=admin.id,
            action="manual.check",
            entity_type="system",
            entity_id="sys-1",
            details={"secret_token": "raw-secret", "safe_note": "visible"},
        )
    )
    db_session.commit()

    client, cfg = _client(app_settings, db_session, tmp_path)
    cit_h = _headers(citizen, "citizen", cfg)
    auth_h = _headers(auth_1, "authority", cfg)
    adm_h = _headers(admin, "admin", cfg)

    with client:
        # Non-admins denied audit logs/admin activity; non-authority denied /authority/activity
        assert client.get("/api/v1/admin/audit-logs", headers=cit_h).status_code == 403
        assert client.get("/api/v1/admin/audit-logs", headers=auth_h).status_code == 403
        assert (
            client.get(
                f"/api/v1/admin/authorities/{auth_1.id}/activity",
                headers=auth_h,
            ).status_code
            == 403
        )
        assert client.get("/api/v1/authority/activity", headers=cit_h).status_code == 403
        assert client.get("/api/v1/authority/activity", headers=adm_h).status_code == 403

        # Target user in /admin/authorities/{id}/activity must be authority
        assert (
            client.get(
                f"/api/v1/admin/authorities/{citizen.id}/activity",
                headers=adm_h,
            ).status_code
            == 422
        )

        # Confirm NO update or delete methods exist on history, timeline, audit-logs, or activity
        for ro_path in (
            f"/api/v1/reports/{uuid.uuid4()}/timeline",
            f"/api/v1/reports/{uuid.uuid4()}/history",
            "/api/v1/admin/audit-logs",
            f"/api/v1/admin/authorities/{auth_1.id}/activity",
            "/api/v1/authority/activity",
        ):
            for method in ("POST", "PATCH", "PUT", "DELETE"):
                resp = client.request(method, ro_path, headers=adm_h)
                assert resp.status_code == 405

        # Audit log filters & redaction
        filtered = client.get(
            f"/api/v1/admin/audit-logs?actor={admin.id}&action=user.create&entity={auth_1.id}",
            headers=adm_h,
        )
        assert filtered.status_code == 200
        assert filtered.json()["total"] == 1
        det = filtered.json()["items"][0]["details"]
        assert "password" not in det and "temporary_password" not in det
        assert det["nested"] == {"ok": "kept"}

        raw_redacted = client.get(
            "/api/v1/admin/audit-logs?entity=system&action=manual.check",
            headers=adm_h,
        ).json()
        assert raw_redacted["items"][0]["details"] == {"safe_note": "visible"}

        now = datetime.now(UTC)
        assert (
            client.get(
                f"/api/v1/admin/audit-logs?date_from={(now + timedelta(days=1)).isoformat()}"
                f"&date_to={now.isoformat()}",
                headers=adm_h,
            ).status_code
            == 422
        )

        # Authority performs assigned work -> appears in both /authority/activity and admin activity
        rep = HazardReport(
            user_id=citizen.id,
            category_id=pothole.id,
            description="Signal malfunction report for authority activity test.",
            location=WKTElement("POINT(73.8567 18.5204)", srid=4326),
            location_source="gps",
            status="verified",
        )
        db_session.add(rep)
        db_session.commit()

        client.post(
            f"/api/v1/reports/{rep.id}/assignments",
            headers=adm_h,
            json={"department_id": str(dept.id), "assignee_id": str(auth_1.id)},
        ).raise_for_status()
        client.post(
            f"/api/v1/authority/reports/{rep.id}/start",
            headers=auth_h,
            json={"remarks": "Arrived at site"},
        ).raise_for_status()
        client.post(
            f"/api/v1/authority/reports/{rep.id}/resolve",
            headers=auth_h,
            json={"resolution_notes": "Replaced broken signal controller box."},
        ).raise_for_status()

        own_act = client.get("/api/v1/authority/activity", headers=auth_h)
        assert own_act.status_code == 200
        adm_act = client.get(f"/api/v1/admin/authorities/{auth_1.id}/activity", headers=adm_h)
        assert adm_act.status_code == 200

        for body in (own_act.json(), adm_act.json()):
            assert body["authority_id"] == str(auth_1.id)
            assert body["department_name"] == "Traffic Engineering"
            assert body["summary"] == {
                "active_assignments": 1,
                "total_assignments": 1,
                "started_count": 1,
                "resolved_count": 1,
            }
            assert [i["action"] for i in body["items"]] == [
                "authority.report_resolved",
                "authority.work_started",
            ]


def test_b03_to_b11_all_mutating_admin_and_authority_actions_audited(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
) -> None:
    seed_database(db_session)
    citizen = _make_user(
        db_session, role_name="citizen", email="cov_cit@example.com", name="Cov Cit"
    )
    admin = _make_user(db_session, role_name="admin", email="cov_adm@example.com", name="Cov Adm")
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    water = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "waterlogging"))
    assert pothole is not None and water is not None

    client, cfg = _client(app_settings, db_session, tmp_path)
    cit_h = _headers(citizen, "citizen", cfg)
    adm_h = _headers(admin, "admin", cfg)

    with client:
        # B03: departments, categories, users
        d1 = client.post("/api/v1/departments", headers=adm_h, json={"name": "Cov Dept 1"}).json()
        d2 = client.post("/api/v1/departments", headers=adm_h, json={"name": "Cov Dept 2"}).json()
        client.patch(
            f"/api/v1/departments/{d1['id']}",
            headers=adm_h,
            json={"name": "Cov Dept 1 Updated"},
        ).raise_for_status()
        client.patch(
            f"/api/v1/categories/{pothole.id}",
            headers=adm_h,
            json={"description": "Updated pothole description"},
        ).raise_for_status()

        u_auth = client.post(
            "/api/v1/users",
            headers=adm_h,
            json={
                "name": "Cov Authority",
                "email": "cov_auth@example.com",
                "role": "authority",
                "department_id": d1["id"],
                "temporary_password": "Password123",
            },
        ).json()
        u_temp = client.post(
            "/api/v1/users",
            headers=adm_h,
            json={
                "name": "Temp Admin",
                "email": "cov_temp@example.com",
                "role": "admin",
                "temporary_password": "Password123",
            },
        ).json()
        client.patch(
            f"/api/v1/users/{u_auth['id']}",
            headers=adm_h,
            json={"department_id": d2["id"]},
        ).raise_for_status()
        client.delete(f"/api/v1/users/{u_temp['id']}", headers=adm_h).raise_for_status()

        # Citizen submits two reports
        r1_resp = client.post(
            "/api/v1/reports",
            headers=cit_h,
            data={
                "category_id": str(pothole.id),
                "description": "Primary report for full audit coverage test.",
                "latitude": "18.5204",
                "longitude": "73.8567",
                "location_source": "gps",
            },
            files=[("images", ("c1.png", _png_bytes(), "image/png"))],
        )
        assert r1_resp.status_code == 201
        r1 = r1_resp.json()
        r2_resp = client.post(
            "/api/v1/reports",
            headers=cit_h,
            data={
                "category_id": str(pothole.id),
                "description": "Duplicate candidate for full audit coverage test.",
                "latitude": "18.5204",
                "longitude": "73.8567",
                "location_source": "gps",
            },
            files=[("images", ("c2.png", _png_bytes(), "image/png"))],
        )
        assert r2_resp.status_code == 201

        # B06: analysis.rerun
        client.post(f"/api/v1/reports/{r1['id']}/analysis/rerun", headers=adm_h).raise_for_status()

        # B07: duplicate.confirmed, duplicate.dismissed, report.duplicate_unlinked
        matches = client.get("/api/v1/duplicates?decision=pending", headers=adm_h).json()["items"]
        assert len(matches) >= 1
        m_confirm_id = matches[0]["id"]
        confirm_res = client.post(
            f"/api/v1/duplicates/{m_confirm_id}/decision",
            headers=adm_h,
            json={"decision": "confirmed"},
        )
        confirm_res.raise_for_status()
        dup_id = confirm_res.json()["duplicate_report_id"]
        client.delete(
            f"/api/v1/reports/{dup_id}/duplicate-link",
            headers=adm_h,
        ).raise_for_status()

        r3 = HazardReport(
            user_id=citizen.id,
            category_id=pothole.id,
            description="Third report for dismiss match audit.",
            location=WKTElement("POINT(73.8567 18.5204)", srid=4326),
            location_source="gps",
        )
        db_session.add(r3)
        db_session.flush()
        dm_dismiss = DuplicateMatch(
            report_id=r3.id,
            candidate_id=uuid.UUID(r1["id"]),
            distance_m=1.0,
            total_score=0.95,
            decision="pending",
        )
        db_session.add(dm_dismiss)
        db_session.commit()
        client.post(
            f"/api/v1/duplicates/{dm_dismiss.id}/decision",
            headers=adm_h,
            json={"decision": "dismissed"},
        ).raise_for_status()

        # B08: report.location_risk_updated
        client.patch(
            f"/api/v1/reports/{r1['id']}/location-risk",
            headers=adm_h,
            json={"location_risk": 0.9, "reason": "School zone"},
        ).raise_for_status()

        # B10: priority.override_set, priority.override_removed
        client.post(
            f"/api/v1/reports/{r1['id']}/priority/override",
            headers=adm_h,
            json={"severity": "critical", "reason": "High pedestrian volume"},
        ).raise_for_status()
        client.delete(
            f"/api/v1/reports/{r1['id']}/priority/override",
            headers=adm_h,
        ).raise_for_status()

        # B11: report.category_changed, report.status_changed, assignment.*, authority.*
        client.patch(
            f"/api/v1/reports/{r1['id']}/category",
            headers=adm_h,
            json={"category_id": water.id, "reason": "Actually flooding"},
        ).raise_for_status()
        client.post(
            f"/api/v1/reports/{r1['id']}/status",
            headers=adm_h,
            json={"to_status": "under_review", "remarks": "Triaged"},
        ).raise_for_status()
        client.post(
            f"/api/v1/reports/{r1['id']}/status",
            headers=adm_h,
            json={"to_status": "verified", "remarks": "Verified"},
        ).raise_for_status()

        a1 = client.post(
            f"/api/v1/reports/{r1['id']}/assignments",
            headers=adm_h,
            json={"department_id": d2["id"], "assignee_id": u_auth["id"]},
        ).json()
        a2 = client.post(
            f"/api/v1/reports/{r1['id']}/assignments",
            headers=adm_h,
            json={"department_id": d2["id"], "assignee_id": u_auth["id"]},
        ).json()
        client.request(
            "DELETE",
            f"/api/v1/assignments/{a2['id']}",
            headers=adm_h,
            json={"reason": "Reset assignment"},
        ).raise_for_status()
        client.post(
            f"/api/v1/reports/{r1['id']}/assignments",
            headers=adm_h,
            json={"department_id": d2["id"], "assignee_id": u_auth["id"]},
        ).raise_for_status()
        assert a1["id"] != a2["id"]

        auth_user = db_session.get(User, uuid.UUID(u_auth["id"]))
        assert auth_user is not None
        cov_auth_h = _headers(auth_user, "authority", cfg)
        client.post(
            f"/api/v1/authority/reports/{r1['id']}/start",
            headers=cov_auth_h,
            json={"remarks": "Started"},
        ).raise_for_status()
        client.post(
            f"/api/v1/authority/reports/{r1['id']}/resolve",
            headers=cov_auth_h,
            json={"resolution_notes": "Cleared water drain and verified flow."},
        ).raise_for_status()

        all_logs = client.get("/api/v1/admin/audit-logs?page_size=100", headers=adm_h).json()
        observed_actions = {row["action"] for row in all_logs["items"]}
        expected_actions = {
            "user.create",
            "user.update",
            "user.delete",
            "department.create",
            "department.update",
            "category.update",
            "analysis.rerun",
            "duplicate.confirmed",
            "duplicate.dismissed",
            "report.duplicate_unlinked",
            "report.location_risk_updated",
            "priority.override_set",
            "priority.override_removed",
            "report.status_changed",
            "report.category_changed",
            "assignment.created",
            "assignment.reassigned",
            "assignment.unassigned",
            "authority.work_started",
            "authority.report_resolved",
        }
        assert expected_actions.issubset(observed_actions)
