"""Tests for HazardDetector contract, NullDetector, quality flags, pipeline, and CLI."""

import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app import cli
from app.ai.base import Detection, DetectionResult, HazardDetector
from app.ai.null_detector import NullDetector
from app.ai.preprocessing import assess_image_quality, decode_image_bytes
from app.api.v1.deps import get_background_session_factory, get_detector_dep
from app.core.config import Settings
from app.core.security import create_access_token, hash_password
from app.database.session import get_db
from app.main import create_app
from app.models.ai import AIAnalysis
from app.models.auth import Department, Role, User
from app.models.hazard import HazardCategory, HazardReport, ReportImage
from app.models.workflow import AuditLog, AuthorityAssignment
from app.seed import seed_database
from app.services import analysis_service, status_service
from app.storage.local import LocalStorageBackend


class _FakeDetector(HazardDetector):
    """Test-only fake detector supporting match, mismatch, uncertain, and crash modes."""

    def __init__(
        self,
        *,
        detections: list[Detection] | None = None,
        raise_error: Exception | None = None,
    ) -> None:
        self._detections = detections or []
        self._raise_error = raise_error

    def detect(self, image: np.ndarray) -> DetectionResult:
        if self._raise_error is not None:
            raise self._raise_error
        return DetectionResult(
            model_name="fake-yolo",
            model_version="0.0.1-test",
            detections=self._detections,
            inference_ms=12,
        )


def _image_bytes(
    *,
    width: int = 400,
    height: int = 360,
    fill: tuple[int, int, int] = (128, 128, 128),
    checkerboard: bool = False,
) -> bytes:
    arr = np.full((height, width, 3), fill, dtype=np.uint8)
    if checkerboard:
        for y in range(0, height, 16):
            for x in range(0, width, 16):
                if ((x // 16) + (y // 16)) % 2 == 0:
                    arr[y : y + 16, x : x + 16] = (240, 240, 240)
                else:
                    arr[y : y + 16, x : x + 16] = (15, 15, 15)
    buf = BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="PNG")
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


def _analysis_client(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
    *,
    detector: HazardDetector | None = None,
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
    if detector is not None:
        app.dependency_overrides[get_detector_dep] = lambda: detector
    return TestClient(app, base_url="https://testserver", raise_server_exceptions=False), cfg


def test_real_null_detector_produces_unavailable_and_submission_succeeds(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
) -> None:
    seed_database(db_session)
    citizen = _make_user(db_session, role_name="citizen", email="ai_null@example.com")
    cat = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert cat is not None

    test_client, cfg = _analysis_client(app_settings, db_session, tmp_path)
    headers = _headers(citizen, "citizen", cfg)

    with test_client:
        create_resp = test_client.post(
            "/api/v1/reports",
            headers=headers,
            data={
                "category_id": str(cat.id),
                "description": "Pothole reported while NullDetector is active.",
                "latitude": "18.5204",
                "longitude": "73.8567",
                "location_source": "gps",
            },
            files=[("images", ("sharp.png", _image_bytes(checkerboard=True), "image/png"))],
        )
        assert create_resp.status_code == 201
        report_id = create_resp.json()["id"]
        assert create_resp.json()["status"] == "submitted"

        analysis_resp = test_client.get(
            f"/api/v1/reports/{report_id}/analysis",
            headers=headers,
        )
        assert analysis_resp.status_code == 200
        body = analysis_resp.json()
        assert body["report_id"] == report_id
        assert len(body["analyses"]) == 1
        item = body["analyses"][0]
        assert item["state"] == "unavailable"
        assert item["verdict"] == "unavailable"
        assert item["detections"] == []
        assert item["quality_flags"]["is_blurry"] is False
        assert item["quality_flags"]["is_too_dark"] is False
        assert item["quality_flags"]["is_too_bright"] is False

    # Verify NullDetector directly raises DetectorUnavailable
    with pytest.raises(analysis_service.DetectorUnavailable):
        NullDetector().detect(np.zeros((320, 320, 3), dtype=np.uint8))


def test_quality_checks_flag_blur_darkness_and_brightness(
    app_settings: Settings,
) -> None:
    blurry_img = decode_image_bytes(_image_bytes(fill=(128, 128, 128)))
    blur_flags = assess_image_quality(blurry_img, settings=app_settings)
    assert blur_flags["is_blurry"] is True
    assert blur_flags["is_too_dark"] is False
    assert blur_flags["is_too_bright"] is False

    sharp_img = decode_image_bytes(_image_bytes(checkerboard=True))
    sharp_flags = assess_image_quality(sharp_img, settings=app_settings)
    assert sharp_flags["is_blurry"] is False

    dark_img = decode_image_bytes(_image_bytes(fill=(10, 10, 10)))
    dark_flags = assess_image_quality(dark_img, settings=app_settings)
    assert dark_flags["is_too_dark"] is True
    assert dark_flags["is_too_bright"] is False

    bright_img = decode_image_bytes(_image_bytes(fill=(245, 245, 245)))
    bright_flags = assess_image_quality(bright_img, settings=app_settings)
    assert bright_flags["is_too_bright"] is True
    assert bright_flags["is_too_dark"] is False


@pytest.mark.parametrize(
    ("ai_supported", "detections", "expected_verdict"),
    [
        (
            True,
            [Detection("pothole", 0.85, 0.1, 0.2, 0.6, 0.7)],
            "match",
        ),
        (
            True,
            [Detection("waterlogging", 0.75, 0.1, 0.1, 0.5, 0.5)],
            "mismatch",
        ),
        (
            True,
            [Detection("pothole", 0.35, 0.1, 0.1, 0.5, 0.5)],
            "uncertain",
        ),
        (
            True,
            [],
            "uncertain",
        ),
        (
            False,
            [Detection("pothole", 0.95, 0.1, 0.2, 0.6, 0.7)],
            "uncertain",
        ),
    ],
)
def test_fake_detector_verdicts_and_detections_persisted(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
    ai_supported: bool,
    detections: list[Detection],
    expected_verdict: str,
) -> None:
    seed_database(db_session)
    citizen = _make_user(
        db_session,
        role_name="citizen",
        email=f"verdict_{expected_verdict}_{ai_supported}@example.com",
    )
    cat = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert cat is not None
    cat.ai_supported = ai_supported
    db_session.commit()

    fake = _FakeDetector(detections=detections)
    test_client, cfg = _analysis_client(app_settings, db_session, tmp_path, detector=fake)
    headers = _headers(citizen, "citizen", cfg)

    with test_client:
        rep = test_client.post(
            "/api/v1/reports",
            headers=headers,
            data={
                "category_id": str(cat.id),
                "description": "Testing verdict computation with fake detector.",
                "latitude": "18.5204",
                "longitude": "73.8567",
                "location_source": "manual",
            },
            files=[("images", ("p.png", _image_bytes(checkerboard=True), "image/png"))],
        )
        assert rep.status_code == 201
        rid = rep.json()["id"]

        analysis_resp = test_client.get(f"/api/v1/reports/{rid}/analysis", headers=headers)
        assert analysis_resp.status_code == 200
        item = analysis_resp.json()["analyses"][0]
        assert item["state"] == "completed"
        assert item["verdict"] == expected_verdict
        assert item["model_name"] == "fake-yolo"
        assert len(item["detections"]) == len(detections)

        # AI never changes report status or category
        report_after = test_client.get(f"/api/v1/reports/{rid}", headers=headers).json()
        assert report_after["status"] == "submitted"
        assert report_after["category"]["code"] == "pothole"


def test_report_submission_survives_detector_crash(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
) -> None:
    seed_database(db_session)
    citizen = _make_user(db_session, role_name="citizen", email="crash_cit@example.com")
    cat = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert cat is not None

    crashing = _FakeDetector(raise_error=RuntimeError("Model runtime crashed"))
    test_client, cfg = _analysis_client(app_settings, db_session, tmp_path, detector=crashing)
    headers = _headers(citizen, "citizen", cfg)

    with test_client:
        rep = test_client.post(
            "/api/v1/reports",
            headers=headers,
            data={
                "category_id": str(cat.id),
                "description": "Report must survive a detector crash cleanly.",
                "latitude": "18.5204",
                "longitude": "73.8567",
                "location_source": "gps",
            },
            files=[("images", ("p.png", _image_bytes(fill=(10, 10, 10)), "image/png"))],
        )
        assert rep.status_code == 201
        rid = rep.json()["id"]
        assert rep.json()["status"] == "submitted"

        analysis_resp = test_client.get(f"/api/v1/reports/{rid}/analysis", headers=headers)
        assert analysis_resp.status_code == 200
        item = analysis_resp.json()["analyses"][0]
        assert item["state"] == "failed"
        assert item["verdict"] == "unavailable"
        assert item["quality_flags"]["is_too_dark"] is True
        assert "RuntimeError" in (item["error_message"] or "")


def test_analysis_visibility_admin_rerun_and_post_analysis_hooks(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
) -> None:
    seed_database(db_session)
    dept = Department(name="AI Roads")
    db_session.add(dept)
    db_session.commit()

    owner = _make_user(db_session, role_name="citizen", email="vis_owner@example.com")
    other = _make_user(db_session, role_name="citizen", email="vis_other@example.com")
    auth_unassigned = _make_user(
        db_session,
        role_name="authority",
        email="vis_auth@example.com",
        department_id=dept.id,
    )
    admin = _make_user(db_session, role_name="admin", email="vis_admin@example.com")
    cat = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert cat is not None
    cat.ai_supported = True
    db_session.commit()

    fake = _FakeDetector(detections=[Detection("pothole", 0.9, 0.2, 0.2, 0.7, 0.7)])
    test_client, cfg = _analysis_client(app_settings, db_session, tmp_path, detector=fake)
    owner_h = _headers(owner, "citizen", cfg)
    other_h = _headers(other, "citizen", cfg)
    auth_h = _headers(auth_unassigned, "authority", cfg)
    admin_h = _headers(admin, "admin", cfg)

    hook_calls: list[str] = []

    def _hook_1(_db: Session, _report: HazardReport) -> None:
        hook_calls.append("duplicates")

    def _hook_2(_db: Session, _report: HazardReport) -> None:
        hook_calls.append("priority")

    original_hooks = list(analysis_service.post_analysis_hooks)
    analysis_service.post_analysis_hooks.clear()
    analysis_service.register_post_analysis_hook(_hook_1)
    analysis_service.register_post_analysis_hook(_hook_2)

    try:
        with test_client:
            rep = test_client.post(
                "/api/v1/reports",
                headers=owner_h,
                data={
                    "category_id": str(cat.id),
                    "description": "Testing visibility, rerun, and post_analysis hooks.",
                    "latitude": "18.5204",
                    "longitude": "73.8567",
                    "location_source": "gps",
                },
                files=[("images", ("p.png", _image_bytes(checkerboard=True), "image/png"))],
            )
            assert rep.status_code == 201
            rid = rep.json()["id"]
            assert hook_calls == ["duplicates", "priority"]

            # Unassigned authority -> 403; other citizen on non-rejected -> 200
            assert test_client.get(f"/api/v1/reports/{rid}/analysis").status_code == 401
            assert (
                test_client.get(f"/api/v1/reports/{rid}/analysis", headers=auth_h).status_code
                == 403
            )
            assert (
                test_client.get(f"/api/v1/reports/{rid}/analysis", headers=other_h).status_code
                == 200
            )

            # Non-admins cannot trigger rerun -> 403
            assert (
                test_client.post(
                    f"/api/v1/reports/{rid}/analysis/rerun",
                    headers=owner_h,
                ).status_code
                == 403
            )
            assert (
                test_client.post(
                    f"/api/v1/reports/{rid}/analysis/rerun",
                    headers=auth_h,
                ).status_code
                == 403
            )

            # Admin rerun -> 202 + audit log + hooks run again
            rerun_resp = test_client.post(
                f"/api/v1/reports/{rid}/analysis/rerun",
                headers=admin_h,
            )
            assert rerun_resp.status_code == 202
            assert hook_calls == ["duplicates", "priority", "duplicates", "priority"]

            audit = db_session.scalar(
                select(AuditLog).where(
                    AuditLog.action == "analysis.rerun",
                    AuditLog.entity_id == rid,
                )
            )
            assert audit is not None

            # Reject report -> other citizen blocked (403); assigned authority allowed (200)
            report_obj = db_session.get(HazardReport, uuid.UUID(rid))
            assert report_obj is not None
            db_session.add(
                AuthorityAssignment(
                    report_id=report_obj.id,
                    department_id=dept.id,
                    assignee_id=None,
                    assigned_by=admin.id,
                    is_active=True,
                )
            )
            db_session.flush()
            status_service.transition(report_obj, "under_review", admin)
            status_service.transition(report_obj, "rejected", admin, "Duplicate")

            assert (
                test_client.get(f"/api/v1/reports/{rid}/analysis", headers=other_h).status_code
                == 403
            )
            assert (
                test_client.get(f"/api/v1/reports/{rid}/analysis", headers=auth_h).status_code
                == 200
            )
    finally:
        analysis_service.post_analysis_hooks[:] = original_hooks


def test_cli_reprocess_reconciles_stale_pending_analyses(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_database(db_session)
    citizen = _make_user(db_session, role_name="citizen", email="reproc@example.com")
    cat = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert cat is not None

    cfg = app_settings.model_copy(update={"UPLOAD_DIR": str(tmp_path)})
    storage = LocalStorageBackend(tmp_path)
    storage.save("2026/12/stale.png", _image_bytes(checkerboard=True))
    storage.save("2026/12/fresh.png", _image_bytes(checkerboard=True))

    from geoalchemy2 import WKTElement

    report = HazardReport(
        user_id=citizen.id,
        category_id=cat.id,
        description="Pending analysis reconciliation test report.",
        location=WKTElement("POINT(73.8567 18.5204)", srid=4326),
        location_source="gps",
    )
    db_session.add(report)
    db_session.flush()

    stale_img = ReportImage(
        report_id=report.id,
        storage_key="2026/12/stale.png",
        mime_type="image/png",
        size_bytes=500,
        width=400,
        height=360,
        sha256="a" * 64,
    )
    fresh_img = ReportImage(
        report_id=report.id,
        storage_key="2026/12/fresh.png",
        mime_type="image/png",
        size_bytes=500,
        width=400,
        height=360,
        sha256="b" * 64,
    )
    db_session.add_all([stale_img, fresh_img])
    db_session.flush()

    now = datetime.now(UTC)
    stale_analysis = AIAnalysis(
        image_id=stale_img.id,
        state="pending",
        created_at=now - timedelta(minutes=15),
    )
    fresh_analysis = AIAnalysis(
        image_id=fresh_img.id,
        state="pending",
        created_at=now - timedelta(minutes=2),
    )
    db_session.add_all([stale_analysis, fresh_analysis])
    db_session.commit()

    def _session_factory() -> Generator[Session, None, None]:
        class _Ctx:
            def __enter__(self) -> Session:
                return db_session

            def __exit__(self, *_args: object) -> None:
                return None

        return _Ctx()  # type: ignore[return-value]

    monkeypatch.setattr(cli, "get_session_factory", lambda: _session_factory)
    monkeypatch.setattr("app.services.analysis_service.get_settings", lambda: cfg)

    exit_code = cli.main(["reprocess"])
    assert exit_code == 0

    db_session.refresh(stale_analysis)
    db_session.refresh(fresh_analysis)
    assert stale_analysis.state == "unavailable"
    assert stale_analysis.verdict == "unavailable"
    assert stale_analysis.quality_flags is not None
    assert fresh_analysis.state == "pending"
