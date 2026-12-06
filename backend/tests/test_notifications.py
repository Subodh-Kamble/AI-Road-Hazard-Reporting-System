"""Tests for B14 in-app notifications, triggers, retry idempotency, isolation, and read state."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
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
from app.models.ai import AIAnalysis, AIDetection
from app.models.auth import Department, Role, User
from app.models.hazard import HazardCategory, HazardReport, ReportImage
from app.models.workflow import Notification
from app.seed import seed_database
from app.services import status_service
from app.services.notification_service import (
    notify_assignment,
    notify_critical_report,
    notify_duplicate_linked,
)
from app.services.severity_service import recalculate_priority


def _png_bytes(color: tuple[int, int, int] = (120, 120, 120)) -> bytes:
    buf = BytesIO()
    img = Image.new("RGB", (360, 360), color=color)
    for x in range(40, 320, 20):
        for y in range(40, 320, 20):
            img.putpixel((x, y), (25, 25, 25))
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_user(
    db: Session,
    *,
    role_name: str,
    email: str,
    name: str,
    department_id: uuid.UUID | None = None,
    is_active: bool = True,
) -> User:
    role = db.scalar(select(Role).where(Role.name == role_name))
    assert role is not None
    user = User(
        name=name,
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


def _client(app_settings: Settings, db_session: Session, tmp_path: Path) -> TestClient:
    cfg = app_settings.model_copy(update={"UPLOAD_DIR": str(tmp_path)})
    app = create_app(settings=cfg)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_background_session_factory] = lambda: sessionmaker(
        bind=db_session.get_bind(),
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )
    return TestClient(app)


def test_owner_notifications_on_status_change_and_duplicate_linked(
    db_session: Session,
    app_settings: Settings,
    tmp_path: Path,
) -> None:
    seed_database(db_session)
    c1 = _make_user(db_session, role_name="citizen", email="n-cit1@example.com", name="Cit One")
    c2 = _make_user(db_session, role_name="citizen", email="n-cit2@example.com", name="Cit Two")
    admin = _make_user(db_session, role_name="admin", email="n-adm1@example.com", name="Adm One")
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    photo = _png_bytes()
    with _client(app_settings, db_session, tmp_path) as client:
        h1 = _headers(c1, "citizen", app_settings)
        h2 = _headers(c2, "citizen", app_settings)
        ha = _headers(admin, "admin", app_settings)

        r1_res = client.post(
            "/api/v1/reports",
            headers=h1,
            data={
                "category_id": str(pothole.id),
                "description": "Deep primary pothole reported on Main Road.",
                "latitude": "18.5204",
                "longitude": "73.8567",
                "location_source": "gps",
            },
            files=[("images", ("p1.png", photo, "image/png"))],
        )
        assert r1_res.status_code == 201
        r1 = r1_res.json()

        r2_res = client.post(
            "/api/v1/reports",
            headers=h2,
            data={
                "category_id": str(pothole.id),
                "description": "Same pothole reported shortly after.",
                "latitude": "18.5204",
                "longitude": "73.8567",
                "location_source": "gps",
            },
            files=[("images", ("p2.png", photo, "image/png"))],
        )
        assert r2_res.status_code == 201

        # Status change triggers owner notification for r1 only
        assert (
            client.post(
                f"/api/v1/reports/{r1['id']}/status",
                headers=ha,
                json={"to_status": "under_review", "remarks": "Queued for triage"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/reports/{r1['id']}/status",
                headers=ha,
                json={"to_status": "verified", "remarks": "Confirmed"},
            ).status_code
            == 200
        )

        c1_notifs = client.get("/api/v1/notifications", headers=h1).json()
        assert c1_notifs["total"] == 2
        assert "verified" in c1_notifs["items"][0]["message"]
        assert "under_review" in c1_notifs["items"][1]["message"]
        assert client.get("/api/v1/notifications/unread-count", headers=h1).json() == {
            "unread_count": 2
        }
        assert client.get("/api/v1/notifications/unread-count", headers=h2).json() == {
            "unread_count": 0
        }

        # Duplicate confirmation triggers owner notification on secondary report (c2)
        dups = client.get("/api/v1/duplicates", headers=ha, params={"decision": "pending"}).json()
        assert dups["total"] >= 1
        match_id = dups["items"][0]["id"]

        confirm_res = client.post(
            f"/api/v1/duplicates/{match_id}/decision",
            headers=ha,
            json={"decision": "confirmed"},
        )
        assert confirm_res.status_code == 200
        dup_id = uuid.UUID(confirm_res.json()["duplicate_report_id"])
        prim_id = uuid.UUID(confirm_res.json()["primary_report_id"])
        dup_owner_id = c2.id if str(dup_id) == r2_res.json()["id"] else c1.id
        dup_owner_h = h2 if dup_owner_id == c2.id else h1

        dup_notifs = client.get("/api/v1/notifications", headers=dup_owner_h).json()
        assert any("linked as a duplicate" in n["message"] for n in dup_notifs["items"])

        # Retrying duplicate confirmation & notification helper creates zero extra duplicates
        count_before = len(dup_notifs["items"])
        assert (
            client.post(
                f"/api/v1/duplicates/{match_id}/decision",
                headers=ha,
                json={"decision": "confirmed"},
            ).status_code
            == 200
        )
        notify_duplicate_linked(
            db_session,
            duplicate_owner_id=dup_owner_id,
            duplicate_report_id=dup_id,
            primary_report_id=prim_id,
        )
        db_session.commit()
        assert (
            client.get("/api/v1/notifications", headers=dup_owner_h).json()["total"]
            == count_before
        )


def test_authority_notifications_on_assignment_and_reassignment(
    db_session: Session,
    app_settings: Settings,
    tmp_path: Path,
) -> None:
    seed_database(db_session)
    d1 = Department(name="Notif Roads Dept", is_active=True)
    d2 = Department(name="Notif Drainage Dept", is_active=True)
    db_session.add_all([d1, d2])
    db_session.commit()

    cit = _make_user(db_session, role_name="citizen", email="n-asgn-cit@example.com", name="Cit")
    adm = _make_user(db_session, role_name="admin", email="n-asgn-adm@example.com", name="Adm")
    auth_1 = _make_user(
        db_session,
        role_name="authority",
        email="n-asgn-a1@example.com",
        name="Officer 1",
        department_id=d1.id,
    )
    auth_1_peer = _make_user(
        db_session,
        role_name="authority",
        email="n-asgn-a1p@example.com",
        name="Peer Officer",
        department_id=d1.id,
    )
    auth_2a = _make_user(
        db_session,
        role_name="authority",
        email="n-asgn-a2a@example.com",
        name="Drain 2A",
        department_id=d2.id,
    )
    auth_2b = _make_user(
        db_session,
        role_name="authority",
        email="n-asgn-a2b@example.com",
        name="Drain 2B",
        department_id=d2.id,
    )
    auth_2_inactive = _make_user(
        db_session,
        role_name="authority",
        email="n-asgn-a2i@example.com",
        name="Inactive 2",
        department_id=d2.id,
        is_active=False,
    )
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    with _client(app_settings, db_session, tmp_path) as client:
        hc = _headers(cit, "citizen", app_settings)
        ha = _headers(adm, "admin", app_settings)
        h_a1 = _headers(auth_1, "authority", app_settings)
        h_a1p = _headers(auth_1_peer, "authority", app_settings)
        h_a2a = _headers(auth_2a, "authority", app_settings)
        h_a2b = _headers(auth_2b, "authority", app_settings)

        r = client.post(
            "/api/v1/reports",
            headers=hc,
            data={
                "category_id": str(pothole.id),
                "description": "Hazard needing assignment notification test.",
                "latitude": "18.5204",
                "longitude": "73.8567",
                "location_source": "gps",
            },
            files=[("images", ("a1.png", _png_bytes(), "image/png"))],
        ).json()
        rid = r["id"]

        assert (
            client.post(
                f"/api/v1/reports/{rid}/status",
                headers=ha,
                json={"to_status": "under_review", "remarks": "Triage"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/reports/{rid}/status",
                headers=ha,
                json={"to_status": "verified", "remarks": "Verified"},
            ).status_code
            == 200
        )

        # Specific assignee gets notified; peer does not
        asgn_res = client.post(
            f"/api/v1/reports/{rid}/assignments",
            headers=ha,
            json={"department_id": str(d1.id), "assignee_id": str(auth_1.id), "notes": "Take it"},
        )
        assert asgn_res.status_code == 200
        asgn_id = uuid.UUID(asgn_res.json()["id"])

        a1_notifs = client.get("/api/v1/notifications", headers=h_a1).json()
        assert a1_notifs["total"] == 1
        assert "assigned to you" in a1_notifs["items"][0]["message"]
        assert client.get("/api/v1/notifications", headers=h_a1p).json()["total"] == 0

        # Owner got notified of under_review, verified, and assigned
        assert client.get("/api/v1/notifications", headers=hc).json()["total"] == 3

        # Reassign to d2 without specific assignee -> active officers in d2 get notified
        reasgn_res = client.post(
            f"/api/v1/reports/{rid}/assignments",
            headers=ha,
            json={"department_id": str(d2.id), "notes": "Belongs to drainage"},
        )
        assert reasgn_res.status_code == 200

        a2a_notifs = client.get("/api/v1/notifications", headers=h_a2a).json()
        a2b_notifs = client.get("/api/v1/notifications", headers=h_a2b).json()
        assert a2a_notifs["total"] == 1
        assert "reassigned to department Notif Drainage Dept" in a2a_notifs["items"][0]["message"]
        assert a2b_notifs["total"] == 1

        inactive_cnt = db_session.scalar(
            select(func.count(Notification.id)).where(Notification.user_id == auth_2_inactive.id)
        )
        assert inactive_cnt == 0

        # Retry idempotency on assignment trigger
        notify_assignment(
            db_session,
            assignment_id=asgn_id,
            report_id=uuid.UUID(rid),
            department_id=d1.id,
            department_name=d1.name,
            assignee_id=auth_1.id,
            is_reassignment=False,
        )
        db_session.commit()
        assert client.get("/api/v1/notifications", headers=h_a1).json()["total"] == 1


def test_admin_critical_report_notifications_and_no_duplicates_on_retry(
    db_session: Session,
    app_settings: Settings,
    tmp_path: Path,
) -> None:
    seed_database(db_session)
    cit = _make_user(db_session, role_name="citizen", email="n-crit-cit@example.com", name="Cit")
    adm1 = _make_user(db_session, role_name="admin", email="n-crit-a1@example.com", name="Adm 1")
    adm2 = _make_user(db_session, role_name="admin", email="n-crit-a2@example.com", name="Adm 2")
    adm_off = _make_user(
        db_session,
        role_name="admin",
        email="n-crit-off@example.com",
        name="Inactive Adm",
        is_active=False,
    )
    pole = db_session.scalar(
        select(HazardCategory).where(HazardCategory.code == "fallen_utility_pole")
    )
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pole is not None and pothole is not None

    # Scenario A: recalculation promotes report to critical
    rep = HazardReport(
        user_id=cit.id,
        category_id=pole.id,
        description="Fallen utility pole blocking main junction.",
        location=WKTElement("POINT(73.8567 18.5204)", srid=4326),
        location_source="gps",
        location_risk=Decimal("1.0"),
        status="submitted",
        created_at=datetime.now(UTC) - timedelta(days=15),
    )
    db_session.add(rep)
    db_session.flush()
    img = ReportImage(
        report_id=rep.id,
        storage_key="2026/12/crit-test.png",
        mime_type="image/png",
        size_bytes=1234,
        width=400,
        height=400,
        sha256="a" * 64,
    )
    db_session.add(img)
    db_session.flush()
    analysis = AIAnalysis(
        image_id=img.id,
        state="completed",
        verdict="match",
        model_name="test-det",
        model_version="1.0",
    )
    db_session.add(analysis)
    db_session.flush()
    db_session.add(
        AIDetection(
            analysis_id=analysis.id,
            class_label="fallen_utility_pole",
            confidence=Decimal("0.98"),
            x_min=0.1,
            y_min=0.1,
            x_max=0.5,
            y_max=0.5,
        )
    )
    db_session.commit()

    updated, _ = recalculate_priority(db_session, rep.id, settings=app_settings, commit=True)
    assert updated is not None and updated.severity == "critical"

    with _client(app_settings, db_session, tmp_path) as client:
        h_a1 = _headers(adm1, "admin", app_settings)
        h_a2 = _headers(adm2, "admin", app_settings)

        a1_list = client.get("/api/v1/notifications", headers=h_a1).json()
        a2_list = client.get("/api/v1/notifications", headers=h_a2).json()
        assert a1_list["total"] == 1
        assert a2_list["total"] == 1
        assert "critical severity" in a1_list["items"][0]["message"]
        assert (
            db_session.scalar(
                select(func.count(Notification.id)).where(Notification.user_id == adm_off.id)
            )
            == 0
        )

        # Retry / repeated recalculation / manual critical override emits ZERO duplicate alerts
        recalculate_priority(db_session, rep.id, settings=app_settings, commit=True)
        notify_critical_report(db_session, report_id=rep.id)
        db_session.commit()
        assert client.get("/api/v1/notifications", headers=h_a1).json()["total"] == 1
        assert client.get("/api/v1/notifications", headers=h_a2).json()["total"] == 1

        # Scenario B: manual admin override -> critical on another non-critical report notifies once
        rep2 = HazardReport(
            user_id=cit.id,
            category_id=pothole.id,
            description="Moderate pothole manually escalated.",
            location=WKTElement("POINT(73.857 18.521)", srid=4326),
            location_source="manual",
            status="under_review",
            severity="medium",
        )
        db_session.add(rep2)
        db_session.commit()

        ov_res = client.post(
            f"/api/v1/reports/{rep2.id}/priority/override",
            headers=h_a1,
            json={"severity": "critical", "reason": "Urgent school zone hazard."},
        )
        assert ov_res.status_code == 200
        assert client.get("/api/v1/notifications", headers=h_a1).json()["total"] == 2
        assert client.get("/api/v1/notifications", headers=h_a2).json()["total"] == 2


def test_notification_isolation_read_states_filters_and_rollback_atomicity(
    db_session: Session,
    app_settings: Settings,
    tmp_path: Path,
) -> None:
    seed_database(db_session)
    u1 = _make_user(db_session, role_name="citizen", email="n-iso-u1@example.com", name="User 1")
    u2 = _make_user(db_session, role_name="citizen", email="n-iso-u2@example.com", name="User 2")
    adm = _make_user(db_session, role_name="admin", email="n-iso-adm@example.com", name="Adm")
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    rep_u1 = HazardReport(
        user_id=u1.id,
        category_id=pothole.id,
        description="U1 hazard for notification isolation test.",
        location=WKTElement("POINT(73.8567 18.5204)", srid=4326),
        location_source="gps",
        status="submitted",
    )
    rep_u2 = HazardReport(
        user_id=u2.id,
        category_id=pothole.id,
        description="U2 hazard for notification isolation test.",
        location=WKTElement("POINT(73.8568 18.5205)", srid=4326),
        location_source="gps",
        status="submitted",
    )
    db_session.add_all([rep_u1, rep_u2])
    db_session.commit()

    # Rollback atomicity check: uncommitted status transition + rollback persists 0 notifications
    savepoint = db_session.begin_nested()
    status_service.transition(
        rep_u1.id, "under_review", adm, "Should roll back", db=db_session, commit=False
    )
    assert (
        db_session.scalar(
            select(func.count(Notification.id)).where(Notification.user_id == u1.id)
        )
        == 1
    )
    savepoint.rollback()
    assert (
        db_session.scalar(
            select(func.count(Notification.id)).where(Notification.user_id == u1.id)
        )
        == 0
    )

    # Commit 3 notifications for u1 and 1 for u2
    status_service.transition(rep_u1.id, "under_review", adm, "Step 1", db=db_session, commit=True)
    status_service.transition(rep_u1.id, "verified", adm, "Step 2", db=db_session, commit=True)
    status_service.transition(
        rep_u1.id, "rejected", adm, "Invalid duplicate test", db=db_session, commit=True
    )
    status_service.transition(rep_u2.id, "under_review", adm, "U2 step", db=db_session, commit=True)

    with _client(app_settings, db_session, tmp_path) as client:
        h1 = _headers(u1, "citizen", app_settings)
        h2 = _headers(u2, "citizen", app_settings)

        assert client.get("/api/v1/notifications").status_code == 401
        assert client.get("/api/v1/notifications/unread-count", headers=h1).json() == {
            "unread_count": 3
        }
        assert client.get("/api/v1/notifications/unread-count", headers=h2).json() == {
            "unread_count": 1
        }

        u1_page1 = client.get(
            "/api/v1/notifications",
            headers=h1,
            params={"page": 1, "page_size": 2},
        ).json()
        assert u1_page1["total"] == 3
        assert len(u1_page1["items"]) == 2
        first_id = u1_page1["items"][0]["id"]

        u2_notifs = client.get("/api/v1/notifications", headers=h2).json()
        u2_id = u2_notifs["items"][0]["id"]

        # Cross-user access returns 404 (not 200 or 403)
        assert client.post(f"/api/v1/notifications/{u2_id}/read", headers=h1).status_code == 404
        assert client.post(f"/api/v1/notifications/{first_id}/read", headers=h2).status_code == 404

        # Single read
        read_one = client.post(f"/api/v1/notifications/{first_id}/read", headers=h1)
        assert read_one.status_code == 200
        assert read_one.json()["read_at"] is not None
        assert client.get("/api/v1/notifications/unread-count", headers=h1).json() == {
            "unread_count": 2
        }

        # Filter unread=true and unread=false
        unread_list = client.get(
            "/api/v1/notifications", headers=h1, params={"unread": "true"}
        ).json()
        read_list = client.get(
            "/api/v1/notifications", headers=h1, params={"unread": "false"}
        ).json()
        assert unread_list["total"] == 2
        assert read_list["total"] == 1

        # Read-all marks remaining 2 for u1 and leaves u2 untouched
        mark_all = client.post("/api/v1/notifications/read-all", headers=h1)
        assert mark_all.status_code == 200
        assert mark_all.json() == {"marked_read": 2, "unread_count": 0}
        assert client.get("/api/v1/notifications/unread-count", headers=h1).json() == {
            "unread_count": 0
        }
        assert client.get("/api/v1/notifications/unread-count", headers=h2).json() == {
            "unread_count": 1
        }
        # Re-running read-all is a clean no-op
        assert client.post("/api/v1/notifications/read-all", headers=h1).json() == {
            "marked_read": 0,
            "unread_count": 0,
        }
