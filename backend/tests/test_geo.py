"""Tests for B08 geospatial APIs (nearby search, bbox map, location-risk, EXPLAIN index)."""

import math
import uuid
from datetime import UTC, datetime
from decimal import Decimal

from fastapi.testclient import TestClient
from geoalchemy2 import WKTElement
from sqlalchemy import func, insert, select, text
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import create_access_token, hash_password
from app.database.session import get_db
from app.main import create_app
from app.models.auth import Department, Role, User
from app.models.hazard import HazardCategory, HazardReport
from app.models.workflow import AuditLog, AuthorityAssignment
from app.seed import seed_database
from app.services.geospatial_service import build_bbox_geography_filter, build_geography_point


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


def _geo_client(app_settings: Settings, db_session: Session) -> TestClient:
    app = create_app(settings=app_settings)
    app.dependency_overrides[get_db] = lambda: db_session
    return TestClient(app)


def _create_report_row(
    db: Session,
    *,
    user: User,
    category: HazardCategory,
    lat: float,
    lng: float,
    description: str = "Road hazard seeded for geospatial testing.",
    status: str = "submitted",
    severity: str | None = None,
    deleted_at: datetime | None = None,
) -> HazardReport:
    report = HazardReport(
        user_id=user.id,
        category_id=category.id,
        description=description,
        location=WKTElement(f"POINT({lng} {lat})", srid=4326),
        location_source="gps",
        status=status,
        severity=severity,
        deleted_at=deleted_at,
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    return report


def test_nearby_known_distances_radius_edges_and_ordering(
    app_settings: Settings,
    db_session: Session,
) -> None:
    seed_database(db_session)
    citizen = _make_user(db_session, role_name="citizen", email="geo_dist@example.com")
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    origin_lat, origin_lng = 18.5204, 73.8567
    # ~110.7m north, ~995m north (inside default 1000m), ~1005m north (outside 1000m)
    # Using WGS84 local meridional meter conversion (~110,686 m/deg near lat 18.52)
    lat_per_m = 1.0 / 110686.0
    r_near = _create_report_row(
        db_session,
        user=citizen,
        category=pothole,
        lat=origin_lat + 110.0 * lat_per_m,
        lng=origin_lng,
        description="Close pothole roughly 110 meters north.",
    )
    r_edge_in = _create_report_row(
        db_session,
        user=citizen,
        category=pothole,
        lat=origin_lat + 990.0 * lat_per_m,
        lng=origin_lng,
        description="Edge inside pothole roughly 990 meters north.",
    )
    r_edge_out = _create_report_row(
        db_session,
        user=citizen,
        category=pothole,
        lat=origin_lat + 1010.0 * lat_per_m,
        lng=origin_lng,
        description="Edge outside pothole roughly 1010 meters north.",
    )

    client = _geo_client(app_settings, db_session)
    headers = _headers(citizen, "citizen", app_settings)

    with client:
        resp_default = client.get(
            f"/api/v1/geo/nearby?lat={origin_lat}&lng={origin_lng}",
            headers=headers,
        )
        assert resp_default.status_code == 200
        body = resp_default.json()
        assert body["total"] == 2
        ids = [item["id"] for item in body["items"]]
        assert ids == [str(r_near.id), str(r_edge_in.id)]
        assert str(r_edge_out.id) not in ids
        assert 105.0 <= body["items"][0]["distance_m"] <= 115.0
        assert 985.0 <= body["items"][1]["distance_m"] <= 995.0
        assert body["items"][0]["distance_m"] < body["items"][1]["distance_m"]
        assert "user_id" not in body["items"][0]

        # Larger radius 1500m includes r_edge_out; pagination page_size=2 + page=2 works
        resp_wide = client.get(
            f"/api/v1/geo/nearby?lat={origin_lat}&lng={origin_lng}&radius_m=1500&page=2&page_size=2",
            headers=headers,
        )
        assert resp_wide.status_code == 200
        wide_body = resp_wide.json()
        assert wide_body["total"] == 3
        assert len(wide_body["items"]) == 1
        assert wide_body["items"][0]["id"] == str(r_edge_out.id)
        assert 1005.0 <= wide_body["items"][0]["distance_m"] <= 1015.0

        # Radius edges validation
        assert (
            client.get(
                f"/api/v1/geo/nearby?lat={origin_lat}&lng={origin_lng}&radius_m=10000",
                headers=headers,
            ).status_code
            == 200
        )
        assert (
            client.get(
                f"/api/v1/geo/nearby?lat={origin_lat}&lng={origin_lng}&radius_m=0",
                headers=headers,
            ).status_code
            == 422
        )
        assert (
            client.get(
                f"/api/v1/geo/nearby?lat={origin_lat}&lng={origin_lng}&radius_m=10001",
                headers=headers,
            ).status_code
            == 422
        )


def test_map_bbox_validation_and_truncation(
    app_settings: Settings,
    db_session: Session,
) -> None:
    seed_database(db_session)
    citizen = _make_user(db_session, role_name="citizen", email="geo_map@example.com")
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    # Bulk-insert 505 points inside bbox [73.80..73.90, 18.50..18.60] and 3 outside
    rows = [
        {
            "id": uuid.uuid4(),
            "user_id": citizen.id,
            "category_id": pothole.id,
            "description": f"Bulk seeded pothole #{idx} for map truncation test.",
            "location": WKTElement(
                f"POINT({73.81 + (idx % 50) * 0.0015} {18.51 + (idx // 50) * 0.005})",
                srid=4326,
            ),
            "location_source": "gps",
            "status": "submitted",
        }
        for idx in range(505)
    ]
    rows.extend(
        {
            "id": uuid.uuid4(),
            "user_id": citizen.id,
            "category_id": pothole.id,
            "description": f"Outside bbox report #{idx}.",
            "location": WKTElement(f"POINT({74.10 + idx * 0.01} 18.90)", srid=4326),
            "location_source": "gps",
            "status": "submitted",
        }
        for idx in range(3)
    )
    db_session.execute(insert(HazardReport), rows)
    db_session.commit()

    client = _geo_client(app_settings, db_session)
    headers = _headers(citizen, "citizen", app_settings)

    with client:
        # Invalid bbox cases -> 422
        for bad_bbox in (
            "73.8,18.5,73.9",
            "73.8,18.5,73.9,18.6,1",
            "73.8,abc,73.9,18.6",
            "73.9,18.5,73.8,18.6",
            "73.8,18.6,73.9,18.5",
            "73.8,18.5,73.8,18.6",
            "-181,18.5,73.9,18.6",
            "73.8,-91,73.9,18.6",
        ):
            err = client.get(f"/api/v1/geo/map?bbox={bad_bbox}", headers=headers)
            assert err.status_code == 422
            assert err.json()["error"]["code"] == "VALIDATION_ERROR"

        # Valid bbox containing 505 reports -> capped at 500 + truncated=True
        resp = client.get("/api/v1/geo/map?bbox=73.80,18.50,73.90,18.60", headers=headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["truncated"] is True
        assert len(data["markers"]) == 500
        sample = data["markers"][0]
        assert set(sample.keys()) == {"id", "lat", "lng", "category_code", "status", "severity"}
        assert sample["category_code"] == "pothole"

        # Small sub-bbox containing far fewer than 500 -> truncated=False
        small = client.get("/api/v1/geo/map?bbox=73.809,18.509,73.820,18.516", headers=headers)
        assert small.status_code == 200
        assert small.json()["truncated"] is False
        assert 1 <= len(small.json()["markers"]) < 500

        # World-wide tiled bbox succeeds without antipodal geography crash
        world = client.get("/api/v1/geo/map?bbox=-180,-90,180,90", headers=headers)
        assert world.status_code == 200
        assert world.json()["truncated"] is True


def test_geo_filters_and_role_visibility(
    app_settings: Settings,
    db_session: Session,
) -> None:
    seed_database(db_session)
    dept_a = Department(name="Roads Dept")
    dept_b = Department(name="Lighting Dept")
    db_session.add_all([dept_a, dept_b])
    db_session.commit()

    citizen_a = _make_user(db_session, role_name="citizen", email="geo_vis_c1@example.com")
    citizen_b = _make_user(db_session, role_name="citizen", email="geo_vis_c2@example.com")
    auth_a = _make_user(
        db_session,
        role_name="authority",
        email="geo_vis_auth@example.com",
        department_id=dept_a.id,
    )
    admin = _make_user(db_session, role_name="admin", email="geo_vis_admin@example.com")

    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    water = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "waterlogging"))
    assert pothole is not None and water is not None

    lat, lng = 18.5204, 73.8567
    r_submitted_high = _create_report_row(
        db_session,
        user=citizen_a,
        category=pothole,
        lat=lat,
        lng=lng,
        status="submitted",
        severity="high",
    )
    r_assigned_dept = _create_report_row(
        db_session,
        user=citizen_a,
        category=water,
        lat=lat + 0.0005,
        lng=lng,
        status="assigned",
        severity="critical",
    )
    r_assigned_other = _create_report_row(
        db_session,
        user=citizen_a,
        category=pothole,
        lat=lat + 0.0008,
        lng=lng,
        status="assigned",
        severity="low",
    )
    r_rejected = _create_report_row(
        db_session,
        user=citizen_a,
        category=pothole,
        lat=lat + 0.001,
        lng=lng,
        status="rejected",
        severity="low",
    )
    r_deleted = _create_report_row(
        db_session,
        user=citizen_a,
        category=pothole,
        lat=lat + 0.0012,
        lng=lng,
        status="submitted",
        deleted_at=datetime.now(UTC),
    )

    db_session.add_all(
        [
            AuthorityAssignment(
                report_id=r_assigned_dept.id,
                department_id=dept_a.id,
                assignee_id=None,
                assigned_by=admin.id,
                is_active=True,
            ),
            AuthorityAssignment(
                report_id=r_assigned_other.id,
                department_id=dept_b.id,
                assignee_id=None,
                assigned_by=admin.id,
                is_active=True,
            ),
        ]
    )
    db_session.commit()

    client = _geo_client(app_settings, db_session)
    c1_h = _headers(citizen_a, "citizen", app_settings)
    c2_h = _headers(citizen_b, "citizen", app_settings)
    auth_h = _headers(auth_a, "authority", app_settings)
    admin_h = _headers(admin, "admin", app_settings)
    bbox = "73.80,18.50,73.90,18.55"

    with client:
        # Citizen excludes rejected and deleted on both /nearby and /map
        for h in (c1_h, c2_h):
            nearby = client.get(f"/api/v1/geo/nearby?lat={lat}&lng={lng}&radius_m=2000", headers=h)
            assert nearby.status_code == 200
            n_ids = {item["id"] for item in nearby.json()["items"]}
            assert n_ids == {
                str(r_submitted_high.id),
                str(r_assigned_dept.id),
                str(r_assigned_other.id),
            }

            mp = client.get(f"/api/v1/geo/map?bbox={bbox}", headers=h)
            assert mp.status_code == 200
            m_ids = {m["id"] for m in mp.json()["markers"]}
            assert m_ids == n_ids

        # Citizen other-user check: is_mine=False and no user_id
        other_items = client.get(
            f"/api/v1/geo/nearby?lat={lat}&lng={lng}",
            headers=c2_h,
        ).json()["items"]
        assert all(item["is_mine"] is False and "user_id" not in item for item in other_items)

        # Authority sees only actively assigned reports in their department/user scope
        auth_nearby = client.get(
            f"/api/v1/geo/nearby?lat={lat}&lng={lng}&radius_m=2000",
            headers=auth_h,
        )
        assert auth_nearby.status_code == 200
        assert [i["id"] for i in auth_nearby.json()["items"]] == [str(r_assigned_dept.id)]

        auth_map = client.get(f"/api/v1/geo/map?bbox={bbox}", headers=auth_h)
        assert auth_map.status_code == 200
        assert [m["id"] for m in auth_map.json()["markers"]] == [str(r_assigned_dept.id)]

        # Admin sees non-deleted including rejected, excludes deleted
        admin_nearby = client.get(
            f"/api/v1/geo/nearby?lat={lat}&lng={lng}&radius_m=2000",
            headers=admin_h,
        )
        assert admin_nearby.status_code == 200
        admin_ids = {i["id"] for i in admin_nearby.json()["items"]}
        assert str(r_rejected.id) in admin_ids
        assert str(r_deleted.id) not in admin_ids

        # Category (by code & ID), status, and severity filters on both /nearby and /map
        by_code = client.get(
            f"/api/v1/geo/nearby?lat={lat}&lng={lng}&category=waterlogging&status=assigned&severity=critical",
            headers=c1_h,
        )
        assert by_code.status_code == 200
        assert [i["id"] for i in by_code.json()["items"]] == [str(r_assigned_dept.id)]

        by_id_map = client.get(
            f"/api/v1/geo/map?bbox={bbox}&category={pothole.id}&status=submitted&severity=high",
            headers=c1_h,
        )
        assert by_id_map.status_code == 200
        assert [m["id"] for m in by_id_map.json()["markers"]] == [str(r_submitted_high.id)]

        # Invalid filter rejection
        assert (
            client.get(
                f"/api/v1/geo/nearby?lat={lat}&lng={lng}&status=bogus",
                headers=c1_h,
            ).status_code
            == 422
        )
        assert (
            client.get(f"/api/v1/geo/map?bbox={bbox}&severity=extreme", headers=c1_h).status_code
            == 422
        )


def test_admin_location_risk_update_and_audit(
    app_settings: Settings,
    db_session: Session,
) -> None:
    seed_database(db_session)
    citizen = _make_user(db_session, role_name="citizen", email="geo_risk_c@example.com")
    authority = _make_user(db_session, role_name="authority", email="geo_risk_a@example.com")
    admin = _make_user(db_session, role_name="admin", email="geo_risk_admin@example.com")
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    report = _create_report_row(
        db_session,
        user=citizen,
        category=pothole,
        lat=18.5204,
        lng=73.8567,
    )

    client = _geo_client(app_settings, db_session)
    c_h = _headers(citizen, "citizen", app_settings)
    a_h = _headers(authority, "authority", app_settings)
    admin_h = _headers(admin, "admin", app_settings)

    with client:
        # Non-admins forbidden
        for bad_h in (c_h, a_h):
            res = client.patch(
                f"/api/v1/reports/{report.id}/location-risk",
                headers=bad_h,
                json={"location_risk": 0.9, "reason": "Near school crossing"},
            )
            assert res.status_code == 403

        # Validation failures (out of range or blank reason)
        assert (
            client.patch(
                f"/api/v1/reports/{report.id}/location-risk",
                headers=admin_h,
                json={"location_risk": 1.2, "reason": "High traffic junction"},
            ).status_code
            == 422
        )
        assert (
            client.patch(
                f"/api/v1/reports/{report.id}/location-risk",
                headers=admin_h,
                json={"location_risk": 0.85, "reason": "  "},
            ).status_code
            == 422
        )

        # Admin success updates DB & creates audit log
        ok = client.patch(
            f"/api/v1/reports/{report.id}/location-risk",
            headers=admin_h,
            json={"location_risk": 0.875, "reason": "Adjacent to hospital emergency entrance"},
        )
        assert ok.status_code == 200
        body = ok.json()
        assert body["report_id"] == str(report.id)
        assert Decimal(str(body["location_risk"])) == Decimal("0.875")
        assert body["reason"] == "Adjacent to hospital emergency entrance"

        db_session.refresh(report)
        assert report.location_risk == Decimal("0.875")

        audit = db_session.scalar(
            select(AuditLog).where(
                AuditLog.entity_type == "hazard_report",
                AuditLog.entity_id == str(report.id),
                AuditLog.action == "report.location_risk_updated",
            )
        )
        assert audit is not None
        assert audit.actor_id == admin.id
        assert audit.details["previous_location_risk"] == "0.500"
        assert audit.details["new_location_risk"] == "0.875"
        assert audit.details["reason"] == "Adjacent to hospital emergency entrance"


def test_explain_shows_spatial_index_use_on_seeded_rows(
    db_session: Session,
) -> None:
    seed_database(db_session)
    citizen = _make_user(db_session, role_name="citizen", email="geo_explain@example.com")
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    # Seed 800 distributed rows (95% far away, 5% inside query zone)
    rows = []
    for idx in range(800):
        if idx < 40:
            lng = 73.850 + (idx % 10) * 0.0005
            lat = 18.520 + (idx // 10) * 0.0005
        else:
            lng = 70.0 + ((idx * 37) % 1000) * 0.01
            lat = 10.0 + ((idx * 19) % 1000) * 0.01
        rows.append(
            {
                "id": uuid.uuid4(),
                "user_id": citizen.id,
                "category_id": pothole.id,
                "description": f"Seeded explain row {idx} for spatial index verification.",
                "location": WKTElement(f"POINT({lng} {lat})", srid=4326),
                "location_source": "gps",
                "status": "submitted",
            }
        )
    db_session.execute(insert(HazardReport), rows)
    db_session.flush()

    dialect = db_session.get_bind().dialect
    bbox_stmt = select(HazardReport.id).where(
        build_bbox_geography_filter(73.845, 18.515, 73.860, 18.530)
    )
    nearby_origin = build_geography_point(18.5204, 73.8567)
    dwithin_stmt = select(HazardReport.id).where(
        func.ST_DWithin(HazardReport.location, nearby_origin, 1000.0)
    )

    # Verify PostgreSQL planner uses ix_hazard_reports_location GiST index
    db_session.execute(text("SET LOCAL enable_seqscan = off"))
    for stmt in (bbox_stmt, dwithin_stmt):
        compiled = stmt.compile(dialect=dialect, compile_kwargs={"literal_binds": True})
        plan_lines = [r[0] for r in db_session.execute(text(f"EXPLAIN {compiled}")).fetchall()]
        plan_text = "\n".join(plan_lines)
        assert "ix_hazard_reports_location" in plan_text
        assert "Index Scan" in plan_text or "Bitmap Index Scan" in plan_text
    assert math.isfinite(18.5204)
