"""Tests for B09 community verification eligibility, confidence, privacy, and concurrency."""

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
from app.models.verification import CommunityVerification
from app.models.workflow import AuthorityAssignment
from app.seed import seed_database
from app.services import verification_service


def _make_user(
    db: Session,
    *,
    role_name: str,
    email: str,
    created_at: datetime | None = None,
    department_id: uuid.UUID | None = None,
) -> User:
    role = db.scalar(select(Role).where(Role.name == role_name))
    assert role is not None
    ts = created_at or (datetime.now(UTC) - timedelta(hours=1))
    user = User(
        name=f"{role_name.title()} User",
        email=email,
        password_hash=hash_password("Password1"),
        role_id=role.id,
        department_id=department_id,
        is_active=True,
        created_at=ts,
        updated_at=ts,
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


def _seed_report(
    db: Session,
    *,
    owner: User,
    category: HazardCategory,
    lat: float,
    lng: float,
    status: str = "submitted",
    deleted_at: datetime | None = None,
    duplicate_of_id: uuid.UUID | None = None,
) -> HazardReport:
    report = HazardReport(
        user_id=owner.id,
        category_id=category.id,
        description="Road hazard report seeded for community verification test.",
        location=WKTElement(f"POINT({lng} {lat})", srid=4326),
        location_source="gps",
        status=status,
        deleted_at=deleted_at,
        duplicate_of_id=duplicate_of_id,
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    return report


def test_eligibility_rules_status_own_duplicate_distance_age_and_24h_limit(
    app_settings: Settings,
    db_session: Session,
) -> None:
    seed_database(db_session)
    owner = _make_user(db_session, role_name="citizen", email="ver_owner@example.com")
    voter = _make_user(db_session, role_name="citizen", email="ver_voter@example.com")
    new_voter = _make_user(
        db_session,
        role_name="citizen",
        email="ver_new@example.com",
        created_at=datetime.now(UTC) - timedelta(minutes=2),
    )
    authority = _make_user(db_session, role_name="authority", email="ver_auth@example.com")
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    lat0, lng0 = 18.5204, 73.8567
    lat_per_m = 1.0 / 110686.0

    r_submitted = _seed_report(
        db_session, owner=owner, category=pothole, lat=lat0, lng=lng0, status="submitted"
    )
    r_under_review = _seed_report(
        db_session,
        owner=owner,
        category=pothole,
        lat=lat0 + 20 * lat_per_m,
        lng=lng0,
        status="under_review",
    )
    r_verified = _seed_report(
        db_session,
        owner=owner,
        category=pothole,
        lat=lat0 + 40 * lat_per_m,
        lng=lng0,
        status="verified",
    )
    r_assigned = _seed_report(
        db_session, owner=owner, category=pothole, lat=lat0, lng=lng0, status="assigned"
    )
    r_resolved = _seed_report(
        db_session, owner=owner, category=pothole, lat=lat0, lng=lng0, status="resolved"
    )
    r_rejected = _seed_report(
        db_session, owner=owner, category=pothole, lat=lat0, lng=lng0, status="rejected"
    )
    r_deleted = _seed_report(
        db_session,
        owner=owner,
        category=pothole,
        lat=lat0,
        lng=lng0,
        status="submitted",
        deleted_at=datetime.now(UTC),
    )
    r_duplicate = _seed_report(
        db_session,
        owner=owner,
        category=pothole,
        lat=lat0,
        lng=lng0,
        status="submitted",
        duplicate_of_id=r_submitted.id,
    )
    r_far = _seed_report(
        db_session,
        owner=owner,
        category=pothole,
        lat=lat0 + 220 * lat_per_m,
        lng=lng0,
        status="submitted",
    )
    r_own = _seed_report(
        db_session, owner=voter, category=pothole, lat=lat0, lng=lng0, status="submitted"
    )

    cfg = app_settings.model_copy(update={"VERIFICATION_MAX_VOTES_PER_24H": 2})
    client = _client(cfg, db_session)
    voter_h = _headers(voter, "citizen", cfg)
    new_h = _headers(new_voter, "citizen", cfg)
    auth_h = _headers(authority, "authority", cfg)

    with client:
        # Only citizens may call /verifications/eligible or cast votes
        assert (
            client.get(
                f"/api/v1/verifications/eligible?lat={lat0}&lng={lng0}",
                headers=auth_h,
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/reports/{r_submitted.id}/verifications",
                headers=auth_h,
                json={"vote": "confirm", "latitude": lat0, "longitude": lng0},
            ).status_code
            == 403
        )

        # Too-new account (<10 min) gets empty eligible list & 403 ACCOUNT_TOO_NEW
        elig_new = client.get(
            f"/api/v1/verifications/eligible?lat={lat0}&lng={lng0}",
            headers=new_h,
        )
        assert elig_new.status_code == 200
        assert elig_new.json()["total"] == 0
        post_new = client.post(
            f"/api/v1/reports/{r_submitted.id}/verifications",
            headers=new_h,
            json={"vote": "confirm", "latitude": lat0, "longitude": lng0},
        )
        assert post_new.status_code == 403
        assert post_new.json()["error"]["code"] == "ACCOUNT_TOO_NEW"

        # Eligible list includes ONLY submitted, under_review, verified within 200m
        elig = client.get(
            f"/api/v1/verifications/eligible?lat={lat0}&lng={lng0}",
            headers=voter_h,
        )
        assert elig.status_code == 200
        assert [item["id"] for item in elig.json()["items"]] == [
            str(r_submitted.id),
            str(r_under_review.id),
            str(r_verified.id),
        ]

        # Own report forbidden
        own_res = client.post(
            f"/api/v1/reports/{r_own.id}/verifications",
            headers=voter_h,
            json={"vote": "confirm", "latitude": lat0, "longitude": lng0},
        )
        assert own_res.status_code == 403
        assert own_res.json()["error"]["code"] == "OWN_REPORT_VOTE_FORBIDDEN"

        # Deleted -> 404; linked duplicate -> 409; assigned/resolved/rejected -> 409
        assert (
            client.post(
                f"/api/v1/reports/{r_deleted.id}/verifications",
                headers=voter_h,
                json={"vote": "confirm", "latitude": lat0, "longitude": lng0},
            ).status_code
            == 404
        )
        dup_res = client.post(
            f"/api/v1/reports/{r_duplicate.id}/verifications",
            headers=voter_h,
            json={"vote": "confirm", "latitude": lat0, "longitude": lng0},
        )
        assert dup_res.status_code == 409
        assert dup_res.json()["error"]["code"] == "DUPLICATE_REPORT_VOTE_BLOCKED"

        for bad_rep in (r_assigned, r_resolved, r_rejected):
            st_res = client.post(
                f"/api/v1/reports/{bad_rep.id}/verifications",
                headers=voter_h,
                json={"vote": "confirm", "latitude": lat0, "longitude": lng0},
            )
            assert st_res.status_code == 409
            assert st_res.json()["error"]["code"] == "REPORT_NOT_VERIFIABLE"

        # Too far (>200m) -> 422 VOTER_TOO_FAR
        far_res = client.post(
            f"/api/v1/reports/{r_far.id}/verifications",
            headers=voter_h,
            json={"vote": "confirm", "latitude": lat0, "longitude": lng0},
        )
        assert far_res.status_code == 422
        assert far_res.json()["error"]["code"] == "VOTER_TOO_FAR"

        # Dispute requires comment
        no_cmt = client.post(
            f"/api/v1/reports/{r_submitted.id}/verifications",
            headers=voter_h,
            json={"vote": "dispute", "comment": "   ", "latitude": lat0, "longitude": lng0},
        )
        assert no_cmt.status_code == 422

        # Two valid votes succeed -> removes them from eligible; 3rd hits 24h cap (429)
        v1 = client.post(
            f"/api/v1/reports/{r_submitted.id}/verifications",
            headers=voter_h,
            json={"vote": "confirm", "latitude": lat0, "longitude": lng0},
        )
        assert v1.status_code == 201
        v2 = client.post(
            f"/api/v1/reports/{r_under_review.id}/verifications",
            headers=voter_h,
            json={
                "vote": "dispute",
                "comment": "Hazard was already patched.",
                "latitude": lat0,
                "longitude": lng0,
            },
        )
        assert v2.status_code == 201

        assert (
            client.get(
                f"/api/v1/verifications/eligible?lat={lat0}&lng={lng0}",
                headers=voter_h,
            ).json()["total"]
            == 0
        )

        v3 = client.post(
            f"/api/v1/reports/{r_verified.id}/verifications",
            headers=voter_h,
            json={"vote": "confirm", "latitude": lat0, "longitude": lng0},
        )
        assert v3.status_code == 429


def test_confidence_values_privacy_no_status_change_and_priority_hook(
    app_settings: Settings,
    db_session: Session,
) -> None:
    seed_database(db_session)
    dept = Department(name="Traffic Ops")
    db_session.add(dept)
    db_session.commit()

    owner = _make_user(db_session, role_name="citizen", email="conf_owner@example.com")
    c1 = _make_user(db_session, role_name="citizen", email="conf_c1@example.com")
    c2 = _make_user(db_session, role_name="citizen", email="conf_c2@example.com")
    c3 = _make_user(db_session, role_name="citizen", email="conf_c3@example.com")
    authority = _make_user(
        db_session,
        role_name="authority",
        email="conf_auth@example.com",
        department_id=dept.id,
    )
    admin = _make_user(db_session, role_name="admin", email="conf_admin@example.com")
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    lat0, lng0 = 18.5204, 73.8567
    report = _seed_report(
        db_session, owner=owner, category=pothole, lat=lat0, lng=lng0, status="submitted"
    )
    db_session.add(
        AuthorityAssignment(
            report_id=report.id,
            department_id=dept.id,
            assigned_by=admin.id,
            is_active=True,
        )
    )
    db_session.commit()

    hook_calls: list[uuid.UUID] = []

    def _priority_hook(_db: Session, rep: HazardReport) -> None:
        hook_calls.append(rep.id)

    original_hooks = list(verification_service.post_verification_hooks)
    verification_service.post_verification_hooks.clear()
    verification_service.register_post_verification_hook(_priority_hook)

    try:
        client = _client(app_settings, db_session)
        with client:
            # 0 votes -> (0+1)/(0+0+2) = 0.5
            s0 = client.get(
                f"/api/v1/reports/{report.id}/verifications",
                headers=_headers(c1, "citizen", app_settings),
            )
            assert s0.status_code == 200
            assert s0.json()["confidence"] == 0.5
            assert s0.json()["my_vote"] is None
            assert s0.json()["records"] is None

            # 1 confirm -> (1+1)/(1+0+2) = 0.6667
            r1 = client.post(
                f"/api/v1/reports/{report.id}/verifications",
                headers=_headers(c1, "citizen", app_settings),
                json={"vote": "confirm", "latitude": lat0, "longitude": lng0},
            )
            assert r1.status_code == 201
            assert r1.json()["confidence"] == 0.6667
            assert r1.json()["my_vote"] == "confirm"
            assert r1.json()["records"] is None

            # 2 confirms, 1 dispute -> (2+1)/(2+1+2) = 0.6
            client.post(
                f"/api/v1/reports/{report.id}/verifications",
                headers=_headers(c2, "citizen", app_settings),
                json={"vote": "confirm", "latitude": lat0, "longitude": lng0},
            )
            r3 = client.post(
                f"/api/v1/reports/{report.id}/verifications",
                headers=_headers(c3, "citizen", app_settings),
                json={
                    "vote": "dispute",
                    "comment": "Looks minor now.",
                    "latitude": lat0,
                    "longitude": lng0,
                },
            )
            assert r3.status_code == 201
            assert r3.json()["confirms"] == 2
            assert r3.json()["disputes"] == 1
            assert r3.json()["total_votes"] == 3
            assert r3.json()["confidence"] == 0.6
            assert r3.json()["my_vote"] == "dispute"

            # Status stays untouched; hook triggered 3 times; exact voter coords not stored
            db_session.refresh(report)
            assert report.status == "submitted"
            assert hook_calls == [report.id, report.id, report.id]
            stored_cols = set(CommunityVerification.__table__.columns.keys())
            assert "latitude" not in stored_cols and "longitude" not in stored_cols

            # Privacy: citizen & assigned authority do NOT see voter records; admin DOES
            other_view = client.get(
                f"/api/v1/reports/{report.id}/verifications",
                headers=_headers(owner, "citizen", app_settings),
            ).json()
            assert other_view["records"] is None
            assert other_view["my_vote"] is None

            auth_view = client.get(
                f"/api/v1/reports/{report.id}/verifications",
                headers=_headers(authority, "authority", app_settings),
            ).json()
            assert auth_view["records"] is None

            admin_view = client.get(
                f"/api/v1/reports/{report.id}/verifications",
                headers=_headers(admin, "admin", app_settings),
            ).json()
            assert admin_view["records"] is not None
            assert len(admin_view["records"]) == 3
            assert {rec["user_id"] for rec in admin_view["records"]} == {
                str(c1.id),
                str(c2.id),
                str(c3.id),
            }
    finally:
        verification_service.post_verification_hooks[:] = original_hooks


def test_double_vote_and_concurrency_unique_constraint_returns_409_already_voted(
    app_settings: Settings,
    db_session: Session,
    monkeypatch,
) -> None:
    seed_database(db_session)
    owner = _make_user(db_session, role_name="citizen", email="dup_vote_owner@example.com")
    voter = _make_user(db_session, role_name="citizen", email="dup_vote_user@example.com")
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    lat0, lng0 = 18.5204, 73.8567
    report = _seed_report(db_session, owner=owner, category=pothole, lat=lat0, lng=lng0)

    client = _client(app_settings, db_session)
    voter_h = _headers(voter, "citizen", app_settings)

    with client:
        first = client.post(
            f"/api/v1/reports/{report.id}/verifications",
            headers=voter_h,
            json={"vote": "confirm", "latitude": lat0, "longitude": lng0},
        )
        assert first.status_code == 201

        # Normal duplicate attempt -> 409 ALREADY_VOTED
        second = client.post(
            f"/api/v1/reports/{report.id}/verifications",
            headers=voter_h,
            json={
                "vote": "dispute",
                "comment": "Trying to change vote.",
                "latitude": lat0,
                "longitude": lng0,
            },
        )
        assert second.status_code == 409
        assert second.json()["error"]["code"] == "ALREADY_VOTED"

        # Concurrent race bypassing pre-check -> PostgreSQL UniqueViolation -> 409 ALREADY_VOTED
        real_scalar = db_session.scalar
        bypass_once = {"done": False}

        def _race_scalar(stmt, *args, **kwargs):
            sql_text = str(stmt)
            if (
                not bypass_once["done"]
                and "community_verifications.id" in sql_text
                and "count(" not in sql_text.lower()
            ):
                bypass_once["done"] = True
                return None
            return real_scalar(stmt, *args, **kwargs)

        monkeypatch.setattr(db_session, "scalar", _race_scalar)
        raced = client.post(
            f"/api/v1/reports/{report.id}/verifications",
            headers=voter_h,
            json={"vote": "confirm", "latitude": lat0, "longitude": lng0},
        )
        assert raced.status_code == 409
        assert raced.json()["error"]["code"] == "ALREADY_VOTED"
