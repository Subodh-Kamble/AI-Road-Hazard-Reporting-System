"""Tests for B13 SQL-aggregated analytics APIs, IST grouping, PostGIS grid, and permissions."""

import uuid
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from geoalchemy2 import WKTElement
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import create_access_token, hash_password
from app.database.session import get_db
from app.main import create_app
from app.models.auth import Department, Role, User
from app.models.hazard import HazardCategory, HazardReport
from app.models.workflow import AuthorityAssignment
from app.seed import seed_database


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


def _client(app_settings: Settings, db_session: Session) -> TestClient:
    app = create_app(settings=app_settings)
    app.dependency_overrides[get_db] = lambda: db_session
    return TestClient(app)


def _insert_report(
    db: Session,
    *,
    user: User,
    category: HazardCategory,
    lat: float,
    lng: float,
    status: str,
    created_at: datetime,
    severity: str | None = None,
    resolved_at: datetime | None = None,
    deleted_at: datetime | None = None,
    duplicate_of_id: uuid.UUID | None = None,
) -> HazardReport:
    report = HazardReport(
        user_id=user.id,
        category_id=category.id,
        description=f"Analytics fixture {status}",
        location=WKTElement(f"POINT({lng} {lat})", srid=4326),
        location_source="gps",
        status=status,
        severity=severity,
        resolved_at=resolved_at,
        deleted_at=deleted_at,
        duplicate_of_id=duplicate_of_id,
        created_at=created_at,
        updated_at=created_at,
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    return report


def _assign(
    db: Session,
    *,
    report: HazardReport,
    department: Department,
    admin: User,
    assignee: User | None = None,
) -> AuthorityAssignment:
    assignment = AuthorityAssignment(
        report_id=report.id,
        department_id=department.id,
        assignee_id=assignee.id if assignee else None,
        assigned_by=admin.id,
        is_active=True,
    )
    db.add(assignment)
    db.commit()
    db.refresh(assignment)
    return assignment


def test_analytics_permissions_and_filter_validation(
    db_session: Session,
    app_settings: Settings,
) -> None:
    seed_database(db_session)
    dept = Department(name="Analytics Perm Roads", is_active=True)
    db_session.add(dept)
    db_session.commit()

    citizen = _make_user(
        db_session,
        role_name="citizen",
        email="an-cit-perm@example.com",
        name="Citizen",
    )
    admin = _make_user(
        db_session,
        role_name="admin",
        email="an-adm-perm@example.com",
        name="Admin",
    )
    auth_with_dept = _make_user(
        db_session,
        role_name="authority",
        email="an-auth-perm@example.com",
        name="Authority",
        department_id=dept.id,
    )
    auth_no_dept = _make_user(
        db_session,
        role_name="authority",
        email="an-auth-nodept@example.com",
        name="NoDept Authority",
    )

    with _client(app_settings, db_session) as client:
        cit_h = _headers(citizen, "citizen", app_settings)
        adm_h = _headers(admin, "admin", app_settings)
        auth_h = _headers(auth_with_dept, "authority", app_settings)
        no_dept_h = _headers(auth_no_dept, "authority", app_settings)

        admin_paths = [
            "/api/v1/analytics/overview",
            "/api/v1/analytics/categories",
            "/api/v1/analytics/severity",
            "/api/v1/analytics/trends",
            "/api/v1/analytics/locations",
            "/api/v1/analytics/resolution",
            "/api/v1/analytics/authorities",
        ]
        for path in admin_paths:
            assert client.get(path).status_code == 401
            assert client.get(path, headers=cit_h).status_code == 403
            assert client.get(path, headers=auth_h).status_code == 403
            assert client.get(path, headers=adm_h).status_code == 200

        assert client.get("/api/v1/analytics/my-department").status_code == 401
        assert client.get("/api/v1/analytics/my-department", headers=cit_h).status_code == 403
        assert client.get("/api/v1/analytics/my-department", headers=adm_h).status_code == 403
        assert client.get("/api/v1/analytics/my-department", headers=no_dept_h).status_code == 403
        assert client.get("/api/v1/analytics/my-department", headers=auth_h).status_code == 200

        # Invalid parameters
        assert (
            client.get(
                "/api/v1/analytics/overview",
                headers=adm_h,
                params={"from": "2026-12-10", "to": "2026-12-01"},
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/v1/analytics/trends",
                headers=adm_h,
                params={"interval": "day"},
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/v1/analytics/locations",
                headers=adm_h,
                params={"cell_m": 10},
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/v1/analytics/overview",
                headers=adm_h,
                params={"category": "0"},
            ).status_code
            == 422
        )


def test_analytics_empty_database_returns_zeros_and_null_averages(
    db_session: Session,
    app_settings: Settings,
) -> None:
    seed_database(db_session)
    dept = Department(name="Empty Analytics Dept", is_active=True)
    db_session.add(dept)
    db_session.commit()

    admin = _make_user(
        db_session,
        role_name="admin",
        email="an-adm-empty@example.com",
        name="Empty Admin",
    )
    auth = _make_user(
        db_session,
        role_name="authority",
        email="an-auth-empty@example.com",
        name="Empty Auth",
        department_id=dept.id,
    )

    with _client(app_settings, db_session) as client:
        adm_h = _headers(admin, "admin", app_settings)
        auth_h = _headers(auth, "authority", app_settings)

        ov = client.get("/api/v1/analytics/overview", headers=adm_h).json()
        assert ov == {
            "total": 0,
            "by_status": {
                "assigned": 0,
                "in_progress": 0,
                "rejected": 0,
                "resolved": 0,
                "submitted": 0,
                "under_review": 0,
                "verified": 0,
            },
            "pending": 0,
            "critical": 0,
            "linked_duplicates": 0,
        }

        sev = client.get("/api/v1/analytics/severity", headers=adm_h).json()
        assert sev == {
            "by_severity": {"critical": 0, "high": 0, "medium": 0, "low": 0},
            "unscored": 0,
            "total": 0,
        }

        cats = client.get("/api/v1/analytics/categories", headers=adm_h).json()
        assert len(cats) >= 7
        assert all(c["count"] == 0 and c["resolved"] == 0 and c["unresolved"] == 0 for c in cats)

        assert client.get("/api/v1/analytics/trends", headers=adm_h).json()["items"] == []
        filled = client.get(
            "/api/v1/analytics/trends",
            headers=adm_h,
            params={"interval": "month", "from": "2026-10-01", "to": "2026-12-15"},
        ).json()
        assert filled["items"] == [
            {"period": "2026-10-01", "count": 0, "resolved": 0, "linked_duplicates": 0},
            {"period": "2026-11-01", "count": 0, "resolved": 0, "linked_duplicates": 0},
            {"period": "2026-12-01", "count": 0, "resolved": 0, "linked_duplicates": 0},
        ]

        assert client.get("/api/v1/analytics/locations", headers=adm_h).json()["items"] == []

        res = client.get("/api/v1/analytics/resolution", headers=adm_h).json()
        assert res["resolved_count"] == 0
        assert res["median_hours"] is None
        assert res["mean_hours"] is None
        assert res["open_age_buckets"] == {
            "lt_24h": 0,
            "d1_to_3": 0,
            "d3_to_7": 0,
            "d7_to_30": 0,
            "gt_30d": 0,
        }

        auths = client.get("/api/v1/analytics/authorities", headers=adm_h).json()
        dept_item = next(d for d in auths["items"] if d["department_id"] == str(dept.id))
        assert dept_item["assigned"] == 0
        assert dept_item["in_progress"] == 0
        assert dept_item["resolved"] == 0
        assert dept_item["median_hours"] is None

        my_dept = client.get("/api/v1/analytics/my-department", headers=auth_h).json()
        assert my_dept["assigned"] == 0
        assert my_dept["in_progress"] == 0
        assert my_dept["resolved"] == 0
        assert my_dept["mean_hours"] is None
        assert my_dept["median_hours"] is None
        assert my_dept["overview"]["total"] == 0


def test_analytics_fixed_dataset_hand_computed_results_and_filters(
    db_session: Session,
    app_settings: Settings,
) -> None:
    seed_database(db_session)
    dept_alpha = Department(name="Dept Alpha", is_active=True)
    dept_beta = Department(name="Dept Beta", is_active=True)
    db_session.add_all([dept_alpha, dept_beta])
    db_session.commit()

    citizen = _make_user(
        db_session,
        role_name="citizen",
        email="an-fix-cit@example.com",
        name="Fixture Citizen",
    )
    admin = _make_user(
        db_session,
        role_name="admin",
        email="an-fix-adm@example.com",
        name="Fixture Admin",
    )
    auth_alpha = _make_user(
        db_session,
        role_name="authority",
        email="an-fix-alpha@example.com",
        name="Alpha Officer",
        department_id=dept_alpha.id,
    )

    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    water = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "waterlogging"))
    assert pothole is not None and water is not None

    now = datetime.now(UTC)
    # Cell A: near (18.5204, 73.8567); Cell B: (~7km away) (18.5600, 73.9100)
    r1 = _insert_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=18.5204,
        lng=73.8567,
        status="submitted",
        severity="critical",
        created_at=now - timedelta(hours=6),
    )
    _insert_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=18.5205,
        lng=73.8568,
        status="under_review",
        severity="high",
        created_at=now - timedelta(hours=36),
    )
    _insert_report(
        db_session,
        user=citizen,
        category=water,
        lat=18.5600,
        lng=73.9100,
        status="verified",
        severity="medium",
        created_at=now - timedelta(hours=96),
    )
    r4 = _insert_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=18.5204,
        lng=73.8567,
        status="assigned",
        severity="critical",
        created_at=now - timedelta(days=10),
    )
    r5 = _insert_report(
        db_session,
        user=citizen,
        category=water,
        lat=18.5600,
        lng=73.9100,
        status="in_progress",
        severity="low",
        created_at=now - timedelta(days=40),
    )
    r6 = _insert_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=18.5600,
        lng=73.9100,
        status="resolved",
        severity="high",
        created_at=now - timedelta(hours=50),
        resolved_at=(now - timedelta(hours=50)) + timedelta(hours=4),
    )
    r7 = _insert_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=18.5204,
        lng=73.8567,
        status="resolved",
        severity="critical",
        created_at=now - timedelta(hours=100),
        resolved_at=(now - timedelta(hours=100)) + timedelta(hours=10),
    )
    r8 = _insert_report(
        db_session,
        user=citizen,
        category=water,
        lat=18.5204,
        lng=73.8567,
        status="resolved",
        severity="medium",
        created_at=now - timedelta(hours=80),
        resolved_at=(now - timedelta(hours=80)) + timedelta(hours=22),
    )
    _insert_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=18.5204,
        lng=73.8567,
        status="rejected",
        severity=None,
        created_at=now - timedelta(hours=12),
    )
    # Linked duplicate (counted separately) & soft-deleted report (excluded completely)
    _insert_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=18.5204,
        lng=73.8567,
        status="submitted",
        severity="low",
        created_at=now - timedelta(hours=4),
        duplicate_of_id=r1.id,
    )
    _insert_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=18.5204,
        lng=73.8567,
        status="submitted",
        severity="critical",
        created_at=now - timedelta(hours=2),
        deleted_at=now - timedelta(hours=1),
    )

    _assign(db_session, report=r4, department=dept_alpha, admin=admin, assignee=auth_alpha)
    _assign(db_session, report=r5, department=dept_alpha, admin=admin, assignee=auth_alpha)
    _assign(db_session, report=r6, department=dept_alpha, admin=admin, assignee=auth_alpha)
    _assign(db_session, report=r7, department=dept_alpha, admin=admin, assignee=auth_alpha)
    _assign(db_session, report=r8, department=dept_beta, admin=admin)

    with _client(app_settings, db_session) as client:
        adm_h = _headers(admin, "admin", app_settings)
        auth_h = _headers(auth_alpha, "authority", app_settings)

        # 1. Overview
        ov = client.get("/api/v1/analytics/overview", headers=adm_h).json()
        assert ov["total"] == 9
        assert ov["pending"] == 2
        assert ov["critical"] == 3
        assert ov["linked_duplicates"] == 1
        assert ov["by_status"] == {
            "submitted": 1,
            "under_review": 1,
            "verified": 1,
            "assigned": 1,
            "in_progress": 1,
            "resolved": 3,
            "rejected": 1,
        }

        # 2. Categories
        cat_rows = client.get("/api/v1/analytics/categories", headers=adm_h).json()
        cats = {c["code"]: c for c in cat_rows}
        assert cats["pothole"]["count"] == 6
        assert cats["pothole"]["unresolved"] == 3
        assert cats["pothole"]["resolved"] == 2
        assert cats["pothole"]["critical"] == 3
        assert cats["waterlogging"]["count"] == 3
        assert cats["waterlogging"]["unresolved"] == 2
        assert cats["waterlogging"]["resolved"] == 1
        assert cats["waterlogging"]["critical"] == 0

        # 3. Severity
        sev = client.get("/api/v1/analytics/severity", headers=adm_h).json()
        assert sev == {
            "by_severity": {"critical": 3, "high": 2, "medium": 2, "low": 1},
            "unscored": 1,
            "total": 9,
        }

        # 4. Locations (PostGIS 500m grid)
        locs = client.get(
            "/api/v1/analytics/locations",
            headers=adm_h,
            params={"cell_m": 500},
        ).json()
        assert locs["cell_m"] == 500
        assert len(locs["items"]) == 2
        cell_a, cell_b = locs["items"][0], locs["items"][1]
        assert cell_a["count"] == 6
        assert cell_a["unresolved"] == 3
        assert cell_a["critical"] == 3
        assert cell_a["linked_duplicates"] == 1
        assert cell_b["count"] == 3
        assert cell_b["unresolved"] == 2
        assert cell_b["critical"] == 0
        assert cell_b["linked_duplicates"] == 0

        # 5. Resolution + open age buckets
        res = client.get("/api/v1/analytics/resolution", headers=adm_h).json()
        assert res["resolved_count"] == 3
        assert res["median_hours"] == 10.0
        assert res["mean_hours"] == 12.0
        assert res["open_age_buckets"] == {
            "lt_24h": 1,
            "d1_to_3": 1,
            "d3_to_7": 1,
            "d7_to_30": 1,
            "gt_30d": 1,
        }

        # 6. Authorities
        auths = {
            item["department_name"]: item
            for item in client.get("/api/v1/analytics/authorities", headers=adm_h).json()["items"]
        }
        assert auths["Dept Alpha"]["assigned"] == 1
        assert auths["Dept Alpha"]["in_progress"] == 1
        assert auths["Dept Alpha"]["resolved"] == 2
        assert auths["Dept Alpha"]["median_hours"] == 7.0
        assert auths["Dept Beta"]["assigned"] == 0
        assert auths["Dept Beta"]["in_progress"] == 0
        assert auths["Dept Beta"]["resolved"] == 1
        assert auths["Dept Beta"]["median_hours"] == 22.0

        # 7. Authority my-department scoped solely to Dept Alpha
        my_dept = client.get("/api/v1/analytics/my-department", headers=auth_h).json()
        assert my_dept["department_name"] == "Dept Alpha"
        assert my_dept["assigned"] == 1
        assert my_dept["in_progress"] == 1
        assert my_dept["resolved"] == 2
        assert my_dept["median_hours"] == 7.0
        assert my_dept["mean_hours"] == 7.0
        assert my_dept["overview"]["total"] == 4
        assert my_dept["open_age_buckets"] == {
            "lt_24h": 0,
            "d1_to_3": 0,
            "d3_to_7": 0,
            "d7_to_30": 1,
            "gt_30d": 1,
        }

        # 8. Common category + department filters
        filtered_res = client.get(
            "/api/v1/analytics/resolution",
            headers=adm_h,
            params={"category": "pothole", "department": str(dept_alpha.id)},
        ).json()
        assert filtered_res["resolved_count"] == 2
        assert filtered_res["median_hours"] == 7.0
        assert filtered_res["mean_hours"] == 7.0


def test_analytics_asia_kolkata_timezone_boundary_and_empty_periods(
    db_session: Session,
    app_settings: Settings,
) -> None:
    seed_database(db_session)
    citizen = _make_user(
        db_session,
        role_name="citizen",
        email="an-tz-cit@example.com",
        name="TZ Citizen",
    )
    admin = _make_user(
        db_session,
        role_name="admin",
        email="an-tz-adm@example.com",
        name="TZ Admin",
    )
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    # 2026-10-31 18:29:59Z == 2026-10-31 23:59:59 IST -> October 2026
    _insert_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=18.52,
        lng=73.85,
        status="submitted",
        severity="low",
        created_at=datetime(2026, 10, 31, 18, 29, 59, tzinfo=UTC),
    )
    # 2026-10-31 18:30:00Z == 2026-11-01 00:00:00 IST -> November 2026 (crosses month in IST!)
    _insert_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=18.52,
        lng=73.85,
        status="resolved",
        severity="medium",
        created_at=datetime(2026, 10, 31, 18, 30, 0, tzinfo=UTC),
        resolved_at=datetime(2026, 11, 1, 2, 30, 0, tzinfo=UTC),
    )
    # December 2026 intentionally empty; 2026-12-31 19:00:00Z == 2027-01-01 00:30:00 IST -> Jan 2027
    _insert_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=18.52,
        lng=73.85,
        status="submitted",
        severity="high",
        created_at=datetime(2026, 12, 31, 19, 0, 0, tzinfo=UTC),
    )

    with _client(app_settings, db_session) as client:
        adm_h = _headers(admin, "admin", app_settings)

        monthly = client.get(
            "/api/v1/analytics/trends",
            headers=adm_h,
            params={"interval": "month"},
        ).json()
        assert monthly["timezone"] == "Asia/Kolkata"
        assert monthly["items"] == [
            {"period": "2026-10-01", "count": 1, "resolved": 0, "linked_duplicates": 0},
            {"period": "2026-11-01", "count": 1, "resolved": 1, "linked_duplicates": 0},
            {"period": "2026-12-01", "count": 0, "resolved": 0, "linked_duplicates": 0},
            {"period": "2027-01-01", "count": 1, "resolved": 0, "linked_duplicates": 0},
        ]

        # IST date-only range excludes 18:29:59Z (Oct 31 IST) and includes 18:30:00Z (Nov 1 IST)
        weekly = client.get(
            "/api/v1/analytics/trends",
            headers=adm_h,
            params={"interval": "week", "from": "2026-11-01", "to": "2026-11-18"},
        ).json()
        assert weekly["items"] == [
            {"period": "2026-10-26", "count": 1, "resolved": 1, "linked_duplicates": 0},
            {"period": "2026-11-02", "count": 0, "resolved": 0, "linked_duplicates": 0},
            {"period": "2026-11-09", "count": 0, "resolved": 0, "linked_duplicates": 0},
            {"period": "2026-11-16", "count": 0, "resolved": 0, "linked_duplicates": 0},
        ]

        ov_nov = client.get(
            "/api/v1/analytics/overview",
            headers=adm_h,
            params={"from": "2026-11-01", "to": "2026-11-30"},
        ).json()
        assert ov_nov["total"] == 1
        assert ov_nov["by_status"]["resolved"] == 1
