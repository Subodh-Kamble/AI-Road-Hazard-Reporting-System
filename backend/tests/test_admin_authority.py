"""Tests for B11 admin work queue, authority lifecycle, reassignment, unassign, and concurrency."""

import uuid
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from geoalchemy2 import WKTElement
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.v1.deps import get_background_session_factory
from app.core.config import Settings
from app.core.security import create_access_token, hash_password
from app.database.session import get_db
from app.main import create_app
from app.models.auth import Department, Role, User
from app.models.hazard import HazardCategory, HazardReport
from app.models.verification import DuplicateMatch
from app.models.workflow import AuditLog, AuthorityAssignment
from app.seed import seed_database


def _make_user(
    db: Session,
    *,
    role_name: str,
    email: str,
    name: str | None = None,
    department_id: uuid.UUID | None = None,
    is_active: bool = True,
) -> User:
    role = db.scalar(select(Role).where(Role.name == role_name))
    assert role is not None
    user = User(
        name=name or f"{role_name.title()} User",
        email=email,
        password_hash=hash_password("Password1"),
        role_id=role.id,
        department_id=department_id,
        is_active=is_active,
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
    Image.new("RGB", (360, 360), (90, 140, 190)).save(buf, format="PNG")
    return buf.getvalue()


def test_full_lifecycle_submitted_to_resolved_and_admin_queue_filters(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
) -> None:
    seed_database(db_session)
    dept_roads = Department(name="Municipal Roads")
    db_session.add(dept_roads)
    db_session.commit()

    citizen = _make_user(
        db_session, role_name="citizen", email="life_cit@example.com", name="Citizen Reporter"
    )
    authority = _make_user(
        db_session,
        role_name="authority",
        email="life_auth@example.com",
        name="Engineer A",
        department_id=dept_roads.id,
    )
    admin = _make_user(db_session, role_name="admin", email="life_adm@example.com")

    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    fallen_pole = db_session.scalar(
        select(HazardCategory).where(HazardCategory.code == "fallen_utility_pole")
    )
    assert pothole is not None and fallen_pole is not None

    client, cfg = _client(app_settings, db_session, tmp_path)
    cit_h = _headers(citizen, "citizen", cfg)
    auth_h = _headers(authority, "authority", cfg)
    adm_h = _headers(admin, "admin", cfg)

    with client:
        # 1. Citizen submits report
        sub = client.post(
            "/api/v1/reports",
            headers=cit_h,
            data={
                "category_id": str(pothole.id),
                "description": "Deep pothole near bus depot entrance.",
                "latitude": "18.5204",
                "longitude": "73.8567",
                "location_source": "gps",
                "address_text": "Main Bus Depot Road",
            },
            files=[("images", ("hazard.png", _png_bytes(), "image/png"))],
        )
        assert sub.status_code == 201
        rid = sub.json()["id"]
        assert sub.json()["status"] == "submitted"

        # Add a second report with a pending duplicate match to test admin queue filtering/sorting
        other_rep = HazardReport(
            user_id=citizen.id,
            category_id=pothole.id,
            description="Minor pavement crack near park.",
            location=WKTElement("POINT(73.8600 18.5250)", srid=4326),
            location_source="manual",
            priority_score=20,
            severity="low",
        )
        db_session.add(other_rep)
        db_session.flush()
        db_session.add(
            DuplicateMatch(
                report_id=other_rep.id,
                candidate_id=uuid.UUID(rid),
                distance_m=5.0,
                total_score=0.90,
                decision="pending",
            )
        )
        db_session.commit()

        # RBAC checks: non-admin denied admin endpoints; non-authority denied authority endpoints
        assert client.get("/api/v1/admin/reports", headers=cit_h).status_code == 403
        assert client.get("/api/v1/admin/reports", headers=auth_h).status_code == 403
        assert client.get("/api/v1/authority/reports", headers=cit_h).status_code == 403
        assert client.get("/api/v1/authority/reports", headers=adm_h).status_code == 403

        # Admin queue search, pending duplicate filter, and priority sort
        q_search = client.get(
            "/api/v1/admin/reports?search=Bus%20Depot&has_pending_duplicate=true&sort=priority",
            headers=adm_h,
        )
        assert q_search.status_code == 200
        assert q_search.json()["total"] == 1
        assert q_search.json()["items"][0]["report"]["id"] == rid
        assert q_search.json()["items"][0]["reporter"]["email"] == "life_cit@example.com"
        assert q_search.json()["items"][0]["has_pending_duplicate"] is True

        # Admin date range validation
        now = datetime.now(UTC)
        bad_dates = client.get(
            f"/api/v1/admin/reports?date_from={(now + timedelta(days=1)).isoformat()}"
            f"&date_to={now.isoformat()}",
            headers=adm_h,
        )
        assert bad_dates.status_code == 422

        # 2. Admin inspects complete detail
        detail = client.get(f"/api/v1/admin/reports/{rid}", headers=adm_h)
        assert detail.status_code == 200
        d_json = detail.json()
        assert set(d_json.keys()) >= {
            "report",
            "reporter",
            "analysis",
            "duplicates",
            "votes",
            "priority",
            "assignments",
        }
        assert d_json["reporter"]["email"] == "life_cit@example.com"

        # 3. Admin updates category -> recalculates priority and writes audit log
        cat_upd = client.patch(
            f"/api/v1/reports/{rid}/category",
            headers=adm_h,
            json={"category_id": fallen_pole.id, "reason": "Confirmed fallen power pole"},
        )
        assert cat_upd.status_code == 200
        assert cat_upd.json()["category"]["code"] == "fallen_utility_pole"

        # Cannot assign while still submitted -> 409 INVALID_TRANSITION
        early_assign = client.post(
            f"/api/v1/reports/{rid}/assignments",
            headers=adm_h,
            json={"department_id": str(dept_roads.id), "assignee_id": str(authority.id)},
        )
        assert early_assign.status_code == 409
        assert early_assign.json()["error"]["code"] == "INVALID_TRANSITION"

        # 4. Admin transitions submitted -> under_review -> verified
        st1 = client.post(
            f"/api/v1/reports/{rid}/status",
            headers=adm_h,
            json={"to_status": "under_review", "remarks": "Triaged by desk"},
        )
        assert st1.status_code == 200
        assert st1.json()["status"] == "under_review"

        st2 = client.post(
            f"/api/v1/reports/{rid}/status",
            headers=adm_h,
            json={"to_status": "verified", "remarks": "Confirmed valid hazard"},
        )
        assert st2.status_code == 200
        assert st2.json()["status"] == "verified"

        # 5. Admin assigns report -> transitions verified -> assigned in one transaction
        asgn = client.post(
            f"/api/v1/reports/{rid}/assignments",
            headers=adm_h,
            json={
                "department_id": str(dept_roads.id),
                "assignee_id": str(authority.id),
                "notes": "Dispatch crew immediately",
            },
        )
        assert asgn.status_code == 200
        assert asgn.json()["is_active"] is True
        assert asgn.json()["assignee_name"] == "Engineer A"

        # Admin filter by department & status & category finds it
        f_dept = client.get(
            f"/api/v1/admin/reports?status=assigned&department={dept_roads.id}"
            "&category=fallen_utility_pole",
            headers=adm_h,
        )
        assert f_dept.status_code == 200
        assert f_dept.json()["total"] == 1

        # 6. Authority lists & views assignment (no reporter PII), starts work, resolves
        auth_list = client.get("/api/v1/authority/reports", headers=auth_h)
        assert auth_list.status_code == 200
        assert auth_list.json()["total"] == 1
        assert auth_list.json()["items"][0]["report"]["id"] == rid

        auth_det = client.get(f"/api/v1/authority/reports/{rid}", headers=auth_h)
        assert auth_det.status_code == 200
        assert "reporter" not in auth_det.json()

        started = client.post(
            f"/api/v1/authority/reports/{rid}/start",
            headers=auth_h,
            json={"remarks": "Crew on site"},
        )
        assert started.status_code == 200
        assert started.json()["status"] == "in_progress"

        # Resolve with too-short notes -> 422
        short_res = client.post(
            f"/api/v1/authority/reports/{rid}/resolve",
            headers=auth_h,
            json={"resolution_notes": "Done"},
        )
        assert short_res.status_code == 422

        resolved = client.post(
            f"/api/v1/authority/reports/{rid}/resolve",
            headers=auth_h,
            json={"resolution_notes": "Utility pole removed and road cleared safely."},
        )
        assert resolved.status_code == 200
        assert resolved.json()["status"] == "resolved"

        # History shows complete ordered lifecycle
        hist = client.get(f"/api/v1/reports/{rid}/history", headers=adm_h).json()
        assert [h["to_status"] for h in hist] == [
            "submitted",
            "under_review",
            "verified",
            "assigned",
            "in_progress",
            "resolved",
        ]

        # Audit logs recorded sensitive admin & authority actions
        actions = {row.action for row in db_session.scalars(select(AuditLog)).all()}
        assert {
            "report.category_changed",
            "report.status_changed",
            "assignment.created",
            "authority.work_started",
            "authority.report_resolved",
        }.issubset(actions)


def test_reassignment_unassign_cross_department_denied_and_duplicate_block(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
) -> None:
    seed_database(db_session)
    dept_a = Department(name="Dept Alpha")
    dept_b = Department(name="Dept Beta")
    dept_inactive = Department(name="Dept Closed", is_active=False)
    db_session.add_all([dept_a, dept_b, dept_inactive])
    db_session.commit()

    citizen = _make_user(db_session, role_name="citizen", email="reas_cit@example.com")
    auth_a = _make_user(
        db_session, role_name="authority", email="reas_a@example.com", department_id=dept_a.id
    )
    auth_b1 = _make_user(
        db_session, role_name="authority", email="reas_b1@example.com", department_id=dept_b.id
    )
    auth_b2 = _make_user(
        db_session, role_name="authority", email="reas_b2@example.com", department_id=dept_b.id
    )
    auth_inactive = _make_user(
        db_session,
        role_name="authority",
        email="reas_inact@example.com",
        department_id=dept_a.id,
        is_active=False,
    )
    admin = _make_user(db_session, role_name="admin", email="reas_adm@example.com")
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    primary = HazardReport(
        user_id=citizen.id,
        category_id=pothole.id,
        description="Primary verified hazard report.",
        location=WKTElement("POINT(73.8567 18.5204)", srid=4326),
        location_source="gps",
        status="verified",
    )
    linked_dup = HazardReport(
        user_id=citizen.id,
        category_id=pothole.id,
        description="Linked duplicate report.",
        location=WKTElement("POINT(73.8567 18.5204)", srid=4326),
        location_source="gps",
        status="verified",
    )
    db_session.add_all([primary, linked_dup])
    db_session.flush()
    linked_dup.duplicate_of_id = primary.id
    db_session.commit()

    client, cfg = _client(app_settings, db_session, tmp_path)
    adm_h = _headers(admin, "admin", cfg)
    auth_a_h = _headers(auth_a, "authority", cfg)
    auth_b1_h = _headers(auth_b1, "authority", cfg)
    auth_b2_h = _headers(auth_b2, "authority", cfg)

    with client:
        # Linked duplicates cannot be assigned
        dup_assign = client.post(
            f"/api/v1/reports/{linked_dup.id}/assignments",
            headers=adm_h,
            json={"department_id": str(dept_a.id)},
        )
        assert dup_assign.status_code == 409
        assert dup_assign.json()["error"]["code"] == "DUPLICATE_ASSIGNMENT_BLOCKED"

        # Invalid department/assignee checks
        assert (
            client.post(
                f"/api/v1/reports/{primary.id}/assignments",
                headers=adm_h,
                json={"department_id": str(dept_inactive.id)},
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/api/v1/reports/{primary.id}/assignments",
                headers=adm_h,
                json={"department_id": str(dept_a.id), "assignee_id": str(auth_b1.id)},
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/api/v1/reports/{primary.id}/assignments",
                headers=adm_h,
                json={"department_id": str(dept_a.id), "assignee_id": str(auth_inactive.id)},
            ).status_code
            == 422
        )

        # Assign to dept_a (auth_a) and verify cross-dept start/resolve return 403
        a1 = client.post(
            f"/api/v1/reports/{primary.id}/assignments",
            headers=adm_h,
            json={"department_id": str(dept_a.id), "assignee_id": str(auth_a.id)},
        )
        assert a1.status_code == 200
        assert (
            client.post(
                f"/api/v1/authority/reports/{primary.id}/start",
                headers=auth_b1_h,
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/authority/reports/{primary.id}/start",
                headers=auth_a_h,
            ).status_code
            == 200
        )

        # Cross-department inspect and resolve denied
        assert (
            client.get(
                f"/api/v1/authority/reports/{primary.id}",
                headers=auth_b1_h,
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/authority/reports/{primary.id}/resolve",
                headers=auth_b1_h,
                json={"resolution_notes": "Cross-department attempt should fail."},
            ).status_code
            == 403
        )

        # Reassign to auth_b1 -> old assignment kept inactive; status returns to assigned
        a2 = client.post(
            f"/api/v1/reports/{primary.id}/assignments",
            headers=adm_h,
            json={
                "department_id": str(dept_b.id),
                "assignee_id": str(auth_b1.id),
                "notes": "Transfer",
            },
        )
        assert a2.status_code == 200
        a2_id = a2.json()["id"]

        admin_det = client.get(f"/api/v1/admin/reports/{primary.id}", headers=adm_h).json()
        assert admin_det["report"]["status"] == "assigned"
        assert len(admin_det["assignments"]) == 2
        active_flags = [item["is_active"] for item in admin_det["assignments"]]
        assert sorted(active_flags) == [False, True]

        # Old assignee (auth_a) AND other user in Dept B (auth_b2) denied; auth_b1 allowed
        assert (
            client.get(
                f"/api/v1/authority/reports/{primary.id}",
                headers=auth_a_h,
            ).status_code
            == 403
        )
        assert (
            client.get(
                f"/api/v1/authority/reports/{primary.id}",
                headers=auth_b2_h,
            ).status_code
            == 403
        )
        assert (
            client.get("/api/v1/authority/reports", headers=auth_b2_h).json()["total"] == 0
        )
        assert (
            client.get(
                f"/api/v1/authority/reports/{primary.id}",
                headers=auth_b1_h,
            ).status_code
            == 200
        )

        # Unassign ends assignment, keeps history, returns report to verified, revokes access
        unassign = client.request(
            "DELETE",
            f"/api/v1/assignments/{a2_id}",
            headers=adm_h,
            json={"reason": "Wrong department jurisdiction"},
        )
        assert unassign.status_code == 200
        assert unassign.json()["is_active"] is False
        assert unassign.json()["ended_at"] is not None

        after_unassign = client.get(f"/api/v1/admin/reports/{primary.id}", headers=adm_h).json()
        assert after_unassign["report"]["status"] == "verified"
        assert len(after_unassign["assignments"]) == 2
        assert all(item["is_active"] is False for item in after_unassign["assignments"])
        assert (
            client.get(
                f"/api/v1/authority/reports/{primary.id}",
                headers=auth_b1_h,
            ).status_code
            == 403
        )


def test_double_assignment_concurrency_enforces_single_active_assignment(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
    monkeypatch,
) -> None:
    seed_database(db_session)
    dept = Department(name="Dept Concurrency")
    db_session.add(dept)
    db_session.commit()

    citizen = _make_user(db_session, role_name="citizen", email="conc_cit@example.com")
    admin = _make_user(db_session, role_name="admin", email="conc_adm@example.com")
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    report = HazardReport(
        user_id=citizen.id,
        category_id=pothole.id,
        description="Concurrency double assignment test report.",
        location=WKTElement("POINT(73.8567 18.5204)", srid=4326),
        location_source="gps",
        status="verified",
    )
    db_session.add(report)
    db_session.commit()

    client, cfg = _client(app_settings, db_session, tmp_path)
    adm_h = _headers(admin, "admin", cfg)

    with client:
        r1 = client.post(
            f"/api/v1/reports/{report.id}/assignments",
            headers=adm_h,
            json={"department_id": str(dept.id), "notes": "First assign"},
        )
        r2 = client.post(
            f"/api/v1/reports/{report.id}/assignments",
            headers=adm_h,
            json={"department_id": str(dept.id), "notes": "Second assign"},
        )
        assert r1.status_code == 200
        assert r2.status_code == 200

        active_count = db_session.scalar(
            select(func.count(AuthorityAssignment.id)).where(
                AuthorityAssignment.report_id == report.id,
                AuthorityAssignment.is_active.is_(True),
            )
        )
        assert active_count == 1

        # Simulated concurrent race bypassing pre-check hits partial unique index -> 409
        real_scalar = db_session.scalar
        bypass_once = {"done": False}

        def _race_scalar(stmt, *args, **kwargs):
            sql_text = str(stmt)
            if (
                not bypass_once["done"]
                and "authority_assignments" in sql_text
                and "is_active" in sql_text
            ):
                bypass_once["done"] = True
                return None
            return real_scalar(stmt, *args, **kwargs)

        # Transition report back to verified via unassign first, then race two creates
        client.request(
            "DELETE",
            f"/api/v1/assignments/{r2.json()['id']}",
            headers=adm_h,
            json={"reason": "Prepare race test"},
        )
        assert (
            client.post(
                f"/api/v1/reports/{report.id}/assignments",
                headers=adm_h,
                json={"department_id": str(dept.id), "notes": "Winner"},
            ).status_code
            == 200
        )
        monkeypatch.setattr(db_session, "scalar", _race_scalar)
        loser = client.post(
            f"/api/v1/reports/{report.id}/assignments",
            headers=adm_h,
            json={"department_id": str(dept.id), "notes": "Concurrent loser"},
        )
        assert loser.status_code == 409
        assert loser.json()["error"]["code"] in ("ASSIGNMENT_CONFLICT", "INVALID_TRANSITION")
        final_active = db_session.scalar(
            select(func.count(AuthorityAssignment.id)).where(
                AuthorityAssignment.report_id == report.id,
                AuthorityAssignment.is_active.is_(True),
            )
        )
        assert final_active == 1
