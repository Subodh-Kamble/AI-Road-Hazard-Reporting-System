"""Tests for B10 priority rules validation, scoring math, triggers, overrides, and CLI."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from geoalchemy2 import WKTElement
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app import cli
from app.ai.base import Detection, DetectionResult, HazardDetector
from app.api.v1.deps import get_background_session_factory, get_detector_dep
from app.core.config import Settings
from app.core.security import create_access_token, hash_password
from app.database.session import get_db
from app.main import create_app
from app.models.ai import AIAnalysis, AIDetection
from app.models.auth import Role, User
from app.models.hazard import HazardCategory, HazardReport, ReportImage
from app.models.verification import SeverityRecord
from app.models.workflow import AuditLog
from app.seed import seed_database
from app.services import severity_service, status_service


class _FakeDetector(HazardDetector):
    def __init__(self, detections: list[Detection]) -> None:
        self._detections = detections

    def detect(self, image) -> DetectionResult:
        return DetectionResult(
            model_name="fake-yolo",
            model_version="1.0",
            detections=self._detections,
            inference_ms=5,
        )


def _make_user(
    db: Session,
    *,
    role_name: str,
    email: str,
    age_hours: int = 2,
) -> User:
    role = db.scalar(select(Role).where(Role.name == role_name))
    assert role is not None
    ts = datetime.now(UTC) - timedelta(hours=age_hours)
    user = User(
        name=f"{role_name.title()} User",
        email=email,
        password_hash=hash_password("Password1"),
        role_id=role.id,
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


def _client(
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
    return TestClient(app), cfg


def test_hand_calculated_scores_ai_rescaling_bands_and_reproducibility(
    app_settings: Settings,
    db_session: Session,
) -> None:
    seed_database(db_session)
    owner = _make_user(db_session, role_name="citizen", email="pri_math@example.com")
    cat_ai = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    cat_no_ai = db_session.scalar(
        select(HazardCategory).where(HazardCategory.code == "broken_streetlight")
    )
    assert cat_ai is not None and cat_no_ai is not None
    cat_ai.ai_supported = True
    cat_ai.base_risk = Decimal("0.800")
    cat_no_ai.ai_supported = False
    cat_no_ai.base_risk = Decimal("0.600")
    db_session.commit()

    now = datetime.now(UTC)
    created_15d = now - timedelta(days=15)

    # Case 1: AI match (0.90), category=0.80, location=0.50, community=0.50 (0 votes), age=0.50
    # 100 * (0.35*0.80 + 0.20*0.50 + 0.15*0.90 + 0.20*0.50 + 0.10*0.50) = 66.50 -> high
    rep_match = HazardReport(
        user_id=owner.id,
        category_id=cat_ai.id,
        description="Hand calculated AI match report.",
        location=WKTElement("POINT(73.8567 18.5204)", srid=4326),
        location_source="gps",
        location_risk=Decimal("0.500"),
        created_at=created_15d,
        updated_at=created_15d,
    )
    db_session.add(rep_match)
    db_session.flush()
    img1 = ReportImage(
        report_id=rep_match.id,
        storage_key="2026/12/math1.png",
        mime_type="image/png",
        size_bytes=100,
        width=400,
        height=400,
        sha256="a" * 64,
    )
    db_session.add(img1)
    db_session.flush()
    an1 = AIAnalysis(image_id=img1.id, state="completed", verdict="match")
    db_session.add(an1)
    db_session.flush()
    db_session.add_all(
        [
            AIDetection(
                analysis_id=an1.id,
                class_label="pothole",
                confidence=Decimal("0.7200"),
                x_min=0.1,
                y_min=0.1,
                x_max=0.4,
                y_max=0.4,
            ),
            AIDetection(
                analysis_id=an1.id,
                class_label="pothole",
                confidence=Decimal("0.9000"),
                x_min=0.2,
                y_min=0.2,
                x_max=0.5,
                y_max=0.5,
            ),
        ]
    )
    db_session.commit()

    updated, inserted = severity_service.recalculate_priority(
        db_session, rep_match.id, settings=app_settings, now=now
    )
    assert updated is not None and inserted is True
    assert updated.priority_score == Decimal("66.50")
    assert updated.severity == "high"

    # Recalculating again with identical score & version does NOT insert a second row
    _, inserted_again = severity_service.recalculate_priority(
        db_session, rep_match.id, settings=app_settings, now=now
    )
    assert inserted_again is False
    recs = db_session.scalars(
        select(SeverityRecord).where(SeverityRecord.report_id == rep_match.id)
    ).all()
    assert len(recs) == 1

    # Verify stored factors reproduce score identically
    stored = recs[0].factors
    reproduced = sum(
        100.0 * stored["weights"][k] * stored["factors"][k]
        for k in ("category", "location_risk", "ai", "community", "age")
        if stored["factors"][k] is not None
    )
    assert round(reproduced, 2) == float(recs[0].score) == 66.50

    # Case 2: ai_supported=True with mismatch -> ai=0.0 (no rescaling) -> 53.00 -> medium
    an1.verdict = "mismatch"
    db_session.commit()
    updated_mis, inserted_mis = severity_service.recalculate_priority(
        db_session, rep_match.id, settings=app_settings, now=now
    )
    assert updated_mis is not None and inserted_mis is True
    assert updated_mis.priority_score == Decimal("53.00")
    assert updated_mis.severity == "medium"

    # Case 3: ai_supported=False -> ai omitted & weights rescaled over 0.85
    # 100 * (0.35*0.60 + 0.20*0.50 + 0.20*0.50 + 0.10*0.0) / 0.85 = 48.24 -> medium
    rep_no_ai = HazardReport(
        user_id=owner.id,
        category_id=cat_no_ai.id,
        description="Unsupported AI category report for rescaling test.",
        location=WKTElement("POINT(73.8567 18.5204)", srid=4326),
        location_source="gps",
        location_risk=Decimal("0.500"),
        created_at=now,
        updated_at=now,
    )
    db_session.add(rep_no_ai)
    db_session.commit()
    updated_no_ai, _ = severity_service.recalculate_priority(
        db_session, rep_no_ai.id, settings=app_settings, now=now
    )
    assert updated_no_ai is not None
    assert updated_no_ai.priority_score == Decimal("48.24")
    assert updated_no_ai.severity == "medium"
    rec_no_ai = db_session.scalar(
        select(SeverityRecord).where(SeverityRecord.report_id == rep_no_ai.id)
    )
    assert rec_no_ai is not None
    assert rec_no_ai.factors["rescaled"] is True
    assert rec_no_ai.factors["factors"]["ai"] is None

    # Band boundaries exact check: 35 / 55 / 75
    rules = severity_service.load_priority_rules()
    assert severity_service.band_for_score(34.99, rules) == "low"
    assert severity_service.band_for_score(35.00, rules) == "medium"
    assert severity_service.band_for_score(54.99, rules) == "medium"
    assert severity_service.band_for_score(55.00, rules) == "high"
    assert severity_service.band_for_score(74.99, rules) == "high"
    assert severity_service.band_for_score(75.00, rules) == "critical"


def test_triggers_override_persistence_freeze_and_cli_recalc(
    app_settings: Settings,
    db_session: Session,
    tmp_path: Path,
    monkeypatch,
) -> None:
    seed_database(db_session)
    owner = _make_user(db_session, role_name="citizen", email="pri_trig_own@example.com")
    voter = _make_user(db_session, role_name="citizen", email="pri_trig_vot@example.com")
    admin = _make_user(db_session, role_name="admin", email="pri_trig_adm@example.com")

    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    damaged_road = db_session.scalar(
        select(HazardCategory).where(HazardCategory.code == "damaged_road")
    )
    assert pothole is not None and damaged_road is not None
    pothole.ai_supported = True
    db_session.commit()

    buf = BytesIO()
    Image.new("RGB", (360, 360), (100, 120, 140)).save(buf, format="PNG")

    fake = _FakeDetector([Detection("pothole", 0.85, 0.1, 0.1, 0.8, 0.8)])
    client, cfg = _client(app_settings, db_session, tmp_path, detector=fake)
    owner_h = _headers(owner, "citizen", cfg)
    voter_h = _headers(voter, "citizen", cfg)
    admin_h = _headers(admin, "admin", cfg)

    with client:
        # 1. Submission + AI analysis triggers initial severity calculation
        rep = client.post(
            "/api/v1/reports",
            headers=owner_h,
            data={
                "category_id": str(pothole.id),
                "description": "Report testing automatic priority recalculation triggers.",
                "latitude": "18.5204",
                "longitude": "73.8567",
                "location_source": "gps",
            },
            files=[("images", ("p.png", buf.getvalue(), "image/png"))],
        )
        assert rep.status_code == 201
        rid = rep.json()["id"]

        pri_cit = client.get(f"/api/v1/reports/{rid}/priority", headers=owner_h)
        assert pri_cit.status_code == 200
        assert pri_cit.json()["history"] is None
        assert pri_cit.json()["factors"]["ai"] == 0.85
        initial_score = float(pri_cit.json()["priority_score"])

        # 2. Category edit triggers recalculation
        patch_cat = client.patch(
            f"/api/v1/reports/{rid}",
            headers=owner_h,
            json={"category_id": damaged_road.id},
        )
        assert patch_cat.status_code == 200
        after_cat = float(
            client.get(f"/api/v1/reports/{rid}/priority", headers=owner_h).json()["priority_score"]
        )
        assert after_cat != initial_score

        # 3. Admin location-risk triggers recalculation
        risk = client.patch(
            f"/api/v1/reports/{rid}/location-risk",
            headers=admin_h,
            json={"location_risk": 1.0, "reason": "Highway exit ramp"},
        )
        assert risk.status_code == 200
        after_risk = float(
            client.get(f"/api/v1/reports/{rid}/priority", headers=owner_h).json()["priority_score"]
        )
        assert after_risk > after_cat

        # 4. Non-admin cannot override; admin sets manual severity override -> audited
        assert (
            client.post(
                f"/api/v1/reports/{rid}/priority/override",
                headers=owner_h,
                json={"severity": "critical", "reason": "Manual bump"},
            ).status_code
            == 403
        )
        ov = client.post(
            f"/api/v1/reports/{rid}/priority/override",
            headers=admin_h,
            json={"severity": "critical", "reason": "Blocking hospital gate"},
        )
        assert ov.status_code == 200
        assert ov.json()["is_overridden"] is True
        assert ov.json()["severity"] == "critical"

        # 5. Community vote recalculates score BUT preserves overridden severity!
        vote = client.post(
            f"/api/v1/reports/{rid}/verifications",
            headers=voter_h,
            json={
                "vote": "dispute",
                "comment": "Looks smaller from this angle.",
                "latitude": 18.5204,
                "longitude": 73.8567,
            },
        )
        assert vote.status_code == 201
        after_vote = client.get(f"/api/v1/reports/{rid}/priority", headers=admin_h).json()
        assert after_vote["is_overridden"] is True
        assert after_vote["severity"] == "critical"
        assert float(after_vote["priority_score"]) < after_risk
        assert after_vote["history"] is not None and len(after_vote["history"]) >= 4

        # 6. Admin deletes override -> restores computed band severity + audited
        cleared = client.delete(f"/api/v1/reports/{rid}/priority/override", headers=admin_h)
        assert cleared.status_code == 200
        assert cleared.json()["is_overridden"] is False
        assert cleared.json()["severity"] == cleared.json()["computed_severity"]
        assert (
            client.delete(f"/api/v1/reports/{rid}/priority/override", headers=admin_h).status_code
            == 409
        )

        # 7. CLI recalc-priority refreshes active age; reject freezes age; reopen unfreezes
        report_obj = db_session.get(HazardReport, uuid.UUID(rid))
        assert report_obj is not None
        report_obj.created_at = datetime.now(UTC) - timedelta(days=20)
        db_session.commit()

        cli_session_factory = sessionmaker(
            bind=db_session.get_bind(),
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        )
        monkeypatch.setattr(cli, "get_session_factory", lambda: cli_session_factory)
        assert cli.main(["recalc-priority"]) == 0

        aged = client.get(f"/api/v1/reports/{rid}/priority", headers=admin_h).json()
        assert aged["factors"]["age"] >= 0.65

        # Reject freezes age as time passes; reopen unfreezes live age
        status_service.transition(report_obj, "under_review", admin, "Reviewing", db=db_session)
        status_service.transition(report_obj, "rejected", admin, "Closed", db=db_session)
        frozen_age = client.get(f"/api/v1/reports/{rid}/priority", headers=admin_h).json()[
            "factors"
        ]["age"]
        future_now = datetime.now(UTC) + timedelta(days=8)
        severity_service.recalculate_priority(db_session, report_obj.id, now=future_now)
        still_frozen = client.get(f"/api/v1/reports/{rid}/priority", headers=admin_h).json()[
            "factors"
        ]["age"]
        assert still_frozen == frozen_age

        status_service.transition(report_obj, "under_review", admin, "Reopened", db=db_session)
        severity_service.recalculate_priority(db_session, report_obj.id, now=future_now)
        reopened_age = client.get(f"/api/v1/reports/{rid}/priority", headers=admin_h).json()[
            "factors"
        ]["age"]
        assert reopened_age > frozen_age

        audit_actions = {row.action for row in db_session.scalars(select(AuditLog)).all()}
        assert "priority.override_set" in audit_actions
        assert "priority.override_removed" in audit_actions


def test_invalid_priority_weights_fail_at_startup(
    app_settings: Settings,
    tmp_path: Path,
) -> None:
    bad_yaml = tmp_path / "bad_rules.yaml"
    bad_yaml.write_text(
        """
rules_version: "1.0.0"
age_max_days: 30
weights:
  category: 0.50
  location_risk: 0.20
  ai: 0.15
  community: 0.20
  age: 0.10
bands:
  critical: 75.0
  high: 55.0
  medium: 35.0
""".strip(),
        encoding="utf-8",
    )
    bad_cfg = app_settings.model_copy(update={"PRIORITY_RULES_PATH": str(bad_yaml)})
    with pytest.raises(RuntimeError, match="sum to 1.0"):
        create_app(settings=bad_cfg)
