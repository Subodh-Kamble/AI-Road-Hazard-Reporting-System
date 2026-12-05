"""Tests for B07 duplicate detection, scoring, review decisions, chains, and backfill CLI."""

import uuid
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient
from geoalchemy2 import WKTElement
from PIL import Image, ImageDraw
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app import cli
from app.ai.similarity import compute_phash
from app.api.v1.deps import get_background_session_factory
from app.core.config import Settings
from app.core.exceptions import ConflictError
from app.core.security import create_access_token, hash_password
from app.database.session import get_db
from app.main import create_app
from app.models.auth import Department, Role, User
from app.models.hazard import HazardCategory, HazardReport, ReportImage
from app.models.verification import DuplicateMatch
from app.models.workflow import AuditLog, AuthorityAssignment
from app.seed import seed_database
from app.services import duplicate_service, status_service
from app.storage.local import LocalStorageBackend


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


def _pattern_image(variant: str = "checker") -> bytes:
    """Create distinct 360x360 PNG images with widely separated perceptual hashes."""
    arr = np.zeros((360, 360, 3), dtype=np.uint8)
    if variant == "checker":
        for y in range(0, 360, 24):
            for x in range(0, 360, 24):
                if ((x // 24) + (y // 24)) % 2 == 0:
                    arr[y : y + 24, x : x + 24] = (235, 220, 180)
                else:
                    arr[y : y + 24, x : x + 24] = (25, 35, 45)
        img = Image.fromarray(arr, mode="RGB")
        draw = ImageDraw.Draw(img)
        draw.rectangle([70, 70, 290, 290], outline=(240, 40, 40), width=10)
    else:
        for x in range(360):
            val = 230 if (x // 60) % 2 == 0 else 20
            arr[:, x] = (val, 140, 255 - val)
        img = Image.fromarray(arr, mode="RGB")
        draw = ImageDraw.Draw(img)
        draw.ellipse([100, 100, 260, 260], fill=(250, 250, 250))

    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _seed_report(
    db: Session,
    *,
    user: User,
    category: HazardCategory,
    lat: float,
    lng: float,
    status: str = "submitted",
    created_at: datetime | None = None,
    phash: str | None = None,
    sha256: str | None = None,
    deleted_at: datetime | None = None,
    duplicate_of_id: uuid.UUID | None = None,
) -> HazardReport:
    ts = created_at or datetime.now(UTC)
    report = HazardReport(
        user_id=user.id,
        category_id=category.id,
        description="Seeded road hazard for duplicate detection test.",
        location=WKTElement(f"POINT({lng} {lat})", srid=4326),
        location_source="gps",
        status=status,
        duplicate_of_id=duplicate_of_id,
        deleted_at=deleted_at,
        created_at=ts,
        updated_at=ts,
    )
    db.add(report)
    db.flush()

    if phash is not None or sha256 is not None:
        db.add(
            ReportImage(
                report_id=report.id,
                storage_key=f"2026/12/{uuid.uuid4()}.png",
                mime_type="image/png",
                size_bytes=1234,
                width=360,
                height=360,
                sha256=sha256 or uuid.uuid4().hex * 2,
                phash=phash,
            )
        )
    db.commit()
    db.refresh(report)
    return report


def test_same_place_same_photo_flags_pending_and_admin_permissions(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
) -> None:
    seed_database(db_session)
    citizen_a = _make_user(db_session, role_name="citizen", email="dup_c1@example.com")
    citizen_b = _make_user(db_session, role_name="citizen", email="dup_c2@example.com")
    authority = _make_user(db_session, role_name="authority", email="dup_auth@example.com")
    admin = _make_user(db_session, role_name="admin", email="dup_admin@example.com")
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    photo = _pattern_image("checker")
    test_client, cfg = _client(app_settings, db_session, tmp_path)
    c1_h = _headers(citizen_a, "citizen", cfg)
    c2_h = _headers(citizen_b, "citizen", cfg)
    auth_h = _headers(authority, "authority", cfg)
    admin_h = _headers(admin, "admin", cfg)

    with test_client:
        r1 = test_client.post(
            "/api/v1/reports",
            headers=c1_h,
            data={
                "category_id": str(pothole.id),
                "description": "Original pothole near main college gate.",
                "latitude": "18.5204",
                "longitude": "73.8567",
                "location_source": "gps",
            },
            files=[("images", ("p1.png", photo, "image/png"))],
        )
        assert r1.status_code == 201
        r1_id = r1.json()["id"]

        # Verify 64-bit phash persisted automatically
        img1 = db_session.scalar(
            select(ReportImage).where(ReportImage.report_id == uuid.UUID(r1_id))
        )
        assert img1 is not None and img1.phash is not None and len(img1.phash) == 16

        # Second citizen submits the exact same photo at the same spot (~3m away)
        r2 = test_client.post(
            "/api/v1/reports",
            headers=c2_h,
            data={
                "category_id": str(pothole.id),
                "description": "Same pothole near main college gate reported again.",
                "latitude": "18.52042",
                "longitude": "73.85671",
                "location_source": "gps",
            },
            files=[("images", ("p2.png", photo, "image/png"))],
        )
        assert r2.status_code == 201
        r2_id = r2.json()["id"]

        # Never auto-rejected
        assert r2.json()["status"] == "submitted"
        assert r2.json()["duplicate_of_id"] is None

        # Non-admins forbidden on all duplicate endpoints
        for h in (c1_h, auth_h):
            assert test_client.get("/api/v1/duplicates", headers=h).status_code == 403
            assert (
                test_client.get(f"/api/v1/reports/{r2_id}/duplicates", headers=h).status_code
                == 403
            )
            assert (
                test_client.delete(f"/api/v1/reports/{r2_id}/duplicate-link", headers=h).status_code
                == 403
            )

        # Admin lists pending duplicates with explainable factors including exact_copy
        pending = test_client.get("/api/v1/duplicates?decision=pending", headers=admin_h)
        assert pending.status_code == 200
        data = pending.json()
        assert data["total"] == 1
        match = data["items"][0]
        assert {match["report_id"], match["candidate_id"]} == {r1_id, r2_id}
        assert float(match["total_score"]) >= 0.95
        assert match["factors"]["exact_copy"] is True
        assert match["factors"]["min_hamming_distance"] == 0
        assert match["factors"]["image_score"] == 1.0
        assert match["factors"]["category_score"] == 1.0
        assert match["factors"]["rescaled"] is False

        # Side-by-side endpoint returns both reports cleanly
        side = test_client.get(f"/api/v1/reports/{r2_id}/duplicates", headers=admin_h)
        assert side.status_code == 200
        side_json = side.json()
        assert side_json["report"]["id"] == r2_id
        assert len(side_json["matches"]) == 1
        assert side_json["matches"][0]["other_report"]["id"] == r1_id


def test_different_photo_far_apart_and_excluded_statuses(
    app_settings: Settings,
    db_session: Session,
) -> None:
    seed_database(db_session)
    citizen = _make_user(db_session, role_name="citizen", email="dup_excl@example.com")
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    h_checker = compute_phash(_pattern_image("checker"))
    h_stripes = compute_phash(_pattern_image("stripes"))
    sha_same = "a" * 64

    base_lat, base_lng = 18.5204, 73.8567
    now = datetime.now(UTC)

    # Same place, visually very different image (check hamming distance drops total below 0.75)
    diff_hash = format(int(h_checker, 16) ^ 0xFFFFFFFFFFFFFFFF, "016x")
    r_diff_photo = _seed_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=base_lat,
        lng=base_lng,
        created_at=now - timedelta(days=1),
        phash=diff_hash,
    )
    # Far apart (> 50m, ~70m north) with identical image
    r_far = _seed_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=base_lat + (70.0 / 110686.0),
        lng=base_lng,
        created_at=now - timedelta(days=1),
        phash=h_checker,
        sha256=sha_same,
    )
    # Resolved, rejected, deleted, stale (> 90 days), and already-linked duplicate at exact spot
    _seed_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=base_lat,
        lng=base_lng,
        status="resolved",
        created_at=now - timedelta(days=1),
        phash=h_checker,
        sha256=sha_same,
    )
    _seed_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=base_lat,
        lng=base_lng,
        status="rejected",
        created_at=now - timedelta(days=1),
        phash=h_checker,
        sha256=sha_same,
    )
    _seed_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=base_lat,
        lng=base_lng,
        created_at=now - timedelta(days=1),
        deleted_at=now,
        phash=h_checker,
        sha256=sha_same,
    )
    _seed_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=base_lat,
        lng=base_lng,
        created_at=now - timedelta(days=95),
        phash=h_checker,
        sha256=sha_same,
    )
    _seed_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=base_lat,
        lng=base_lng,
        created_at=now - timedelta(days=1),
        duplicate_of_id=r_far.id,
        phash=h_checker,
        sha256=sha_same,
    )

    target = _seed_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=base_lat,
        lng=base_lng,
        created_at=now,
        phash=h_checker,
        sha256=sha_same,
    )

    matches = duplicate_service.detect_duplicates_for_report(
        db_session,
        target.id,
        settings=app_settings,
    )
    assert matches == []
    assert r_diff_photo.id != target.id
    assert h_stripes != h_checker


def test_threshold_edges_and_missing_image_rescaling(
    app_settings: Settings,
    db_session: Session,
) -> None:
    seed_database(db_session)
    citizen = _make_user(db_session, role_name="citizen", email="dup_edge@example.com")
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    h_checker = compute_phash(_pattern_image("checker"))
    now = datetime.now(UTC)
    lat0, lng0 = 18.5204, 73.8567
    lat_per_m = 1.0 / 110686.0

    # At 30m: distance_score ~0.40 -> 0.4*0.4 + 0.35 + 0.15 + 0.10 = 0.76 >= 0.75
    r_above = _seed_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=lat0 + 30.0 * lat_per_m,
        lng=lng0,
        created_at=now,
        phash=h_checker,
    )
    # At distance = 33m -> distance_score ~ 0.34 -> 0.4*0.34 + 0.60 = 0.736 < 0.75
    _seed_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=lat0 + 33.0 * lat_per_m,
        lng=lng0,
        created_at=now,
        phash=h_checker,
    )

    target = _seed_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=lat0,
        lng=lng0,
        created_at=now,
        phash=h_checker,
    )
    matches = duplicate_service.detect_duplicates_for_report(
        db_session,
        target.id,
        settings=app_settings,
    )
    assert len(matches) == 1
    assert matches[0].candidate_id == r_above.id
    assert float(matches[0].total_score) >= 0.75

    # Missing image hash -> weights (0.40, 0.15, 0.10) rescale over 0.65
    no_img_a = _seed_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=lat0 + 1.0,
        lng=lng0,
        created_at=now,
    )
    no_img_b = _seed_report(
        db_session,
        user=citizen,
        category=pothole,
        lat=lat0 + 1.0 + 5.0 * lat_per_m,
        lng=lng0,
        created_at=now,
    )
    rescaled_matches = duplicate_service.detect_duplicates_for_report(
        db_session,
        no_img_b.id,
        settings=app_settings,
    )
    assert len(rescaled_matches) == 1
    assert rescaled_matches[0].candidate_id == no_img_a.id
    assert rescaled_matches[0].image_score is None
    assert rescaled_matches[0].factors["rescaled"] is True
    assert rescaled_matches[0].factors["image_score"] is None
    assert float(rescaled_matches[0].total_score) > 0.90


def test_confirm_earliest_primary_chain_prevention_assignment_block_unlink_and_idempotence(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
) -> None:
    seed_database(db_session)
    dept = Department(name="Road Works")
    db_session.add(dept)
    db_session.commit()

    owner_2 = _make_user(db_session, role_name="citizen", email="dup_chain_o2@example.com")
    owner_1 = _make_user(db_session, role_name="citizen", email="dup_chain_o1@example.com")
    admin = _make_user(db_session, role_name="admin", email="dup_chain_adm@example.com")
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    h_checker = compute_phash(_pattern_image("checker"))
    t0 = datetime.now(UTC) - timedelta(days=3)
    r1 = _seed_report(
        db_session,
        user=owner_1,
        category=pothole,
        lat=18.5204,
        lng=73.8567,
        created_at=t0,
        phash=h_checker,
    )
    r2 = _seed_report(
        db_session,
        user=owner_2,
        category=pothole,
        lat=18.52041,
        lng=73.8567,
        created_at=t0 + timedelta(hours=2),
        phash=h_checker,
    )
    r3 = _seed_report(
        db_session,
        user=owner_2,
        category=pothole,
        lat=18.52042,
        lng=73.8567,
        created_at=t0 + timedelta(hours=4),
        phash=h_checker,
    )

    # First run creates pending matches; rerun is idempotent (keeps 2 matches, not 4)
    first_pass = duplicate_service.detect_duplicates_for_report(
        db_session, r3.id, settings=app_settings
    )
    second_pass = duplicate_service.detect_duplicates_for_report(
        db_session, r3.id, settings=app_settings
    )
    assert len(first_pass) == 2
    assert len(second_pass) == 2
    assert db_session.query(DuplicateMatch).count() == 2

    m_r3_r2 = next(m for m in first_pass if m.candidate_id == r2.id)
    m_r3_r1 = next(m for m in first_pass if m.candidate_id == r1.id)

    test_client, cfg = _client(app_settings, db_session, tmp_path)
    admin_h = _headers(admin, "admin", cfg)
    owner2_h = _headers(owner_2, "citizen", cfg)

    with test_client:
        # Confirm (r3, r2) -> r3 links to earlier r2
        res_23 = test_client.post(
            f"/api/v1/duplicates/{m_r3_r2.id}/decision",
            headers=admin_h,
            json={"decision": "confirmed"},
        )
        assert res_23.status_code == 200
        assert res_23.json()["primary_report_id"] == str(r2.id)
        assert res_23.json()["duplicate_report_id"] == str(r3.id)

        # Create match (r2, r1) and confirm it -> r2 links to r1 AND r3 flattens to r1 (NO chain!)
        duplicate_service.detect_duplicates_for_report(db_session, r2.id, settings=app_settings)
        m_r2_r1 = db_session.scalar(
            select(DuplicateMatch).where(
                DuplicateMatch.report_id == r2.id,
                DuplicateMatch.candidate_id == r1.id,
            )
        )
        assert m_r2_r1 is not None
        res_12 = test_client.post(
            f"/api/v1/duplicates/{m_r2_r1.id}/decision",
            headers=admin_h,
            json={"decision": "confirmed"},
        )
        assert res_12.status_code == 200
        assert res_12.json()["primary_report_id"] == str(r1.id)

        db_session.expire_all()
        assert db_session.get(HazardReport, r2.id).duplicate_of_id == r1.id
        assert db_session.get(HazardReport, r3.id).duplicate_of_id == r1.id
        assert db_session.get(HazardReport, r1.id).duplicate_of_id is None

        # Attempting to confirm (r3, r1) now when both share root r1 -> 409 DUPLICATE_CYCLE
        cyc = test_client.post(
            f"/api/v1/duplicates/{m_r3_r1.id}/decision",
            headers=admin_h,
            json={"decision": "confirmed"},
        )
        assert cyc.status_code == 409
        assert cyc.json()["error"]["code"] == "DUPLICATE_CYCLE"

        # Advance primary r1 to verified -> owner of r2 sees primary_status="verified"
        status_service.transition(r1, "under_review", admin, "Inspecting", db=db_session)
        status_service.transition(r1, "verified", admin, "Verified hazard", db=db_session)

        r2_view = test_client.get(f"/api/v1/reports/{r2.id}", headers=owner2_h)
        assert r2_view.status_code == 200
        assert r2_view.json()["status"] == "submitted"
        assert r2_view.json()["duplicate_of_id"] == str(r1.id)
        assert r2_view.json()["primary_status"] == "verified"

        # Block assigning a linked duplicate via status_service
        status_service.transition(r2, "under_review", admin, "Checking", db=db_session)
        status_service.transition(r2, "verified", admin, "Verified", db=db_session)
        db_session.add(
            AuthorityAssignment(
                report_id=r2.id,
                department_id=dept.id,
                assigned_by=admin.id,
                is_active=True,
            )
        )
        db_session.flush()
        try:
            status_service.transition(r2, "assigned", admin, "Try assign", db=db_session)
            raise AssertionError("Expected linked duplicate assignment to be blocked.")
        except ConflictError as exc:
            assert exc.code == "DUPLICATE_ASSIGNMENT_BLOCKED"

        # Admin unlinks r2 -> link cleared, match dismissed, audited, rerun keeps dismissed
        unlink = test_client.delete(f"/api/v1/reports/{r2.id}/duplicate-link", headers=admin_h)
        assert unlink.status_code == 200
        assert unlink.json()["previous_duplicate_of_id"] == str(r1.id)
        assert unlink.json()["duplicate_of_id"] is None

        db_session.expire_all()
        assert db_session.get(HazardReport, r2.id).duplicate_of_id is None
        assert db_session.get(DuplicateMatch, m_r2_r1.id).decision == "dismissed"

        # Rerun preserves reviewed dismissed decision
        duplicate_service.detect_duplicates_for_report(db_session, r2.id, settings=app_settings)
        db_session.expire_all()
        assert db_session.get(DuplicateMatch, m_r2_r1.id).decision == "dismissed"

        audit_actions = {
            row.action for row in db_session.scalars(select(AuditLog)).all()
        }
        assert "duplicate.confirmed" in audit_actions
        assert "report.duplicate_unlinked" in audit_actions


def test_cli_backfill_phash(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
    monkeypatch,
) -> None:
    seed_database(db_session)
    citizen = _make_user(db_session, role_name="citizen", email="dup_cli@example.com")
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None

    cfg = app_settings.model_copy(update={"UPLOAD_DIR": str(tmp_path)})
    storage = LocalStorageBackend(cfg.upload_dir_path)
    img_bytes = _pattern_image("checker")
    key = "2026/12/backfill_test.png"
    storage.save(key, img_bytes)

    report = HazardReport(
        user_id=citizen.id,
        category_id=pothole.id,
        description="Backfill pHash test report.",
        location=WKTElement("POINT(73.8567 18.5204)", srid=4326),
        location_source="gps",
    )
    db_session.add(report)
    db_session.flush()
    img_row = ReportImage(
        report_id=report.id,
        storage_key=key,
        mime_type="image/png",
        size_bytes=len(img_bytes),
        width=360,
        height=360,
        sha256="b" * 64,
        phash=None,
    )
    db_session.add(img_row)
    db_session.commit()

    cli_session_factory = sessionmaker(
        bind=db_session.get_bind(),
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    monkeypatch.setattr(cli, "get_session_factory", lambda: cli_session_factory)
    monkeypatch.setattr(duplicate_service, "get_settings", lambda: cfg)
    exit_code = cli.main(["backfill-phash"])
    assert exit_code == 0

    db_session.expire_all()
    refreshed = db_session.get(ReportImage, img_row.id)
    assert refreshed is not None
    assert refreshed.phash == compute_phash(img_bytes)
