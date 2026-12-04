"""Tests for database schema, constraints, indexes, and PostGIS spatial queries."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from geoalchemy2 import WKTElement
from sqlalchemy import func, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    AIAnalysis,
    AIDetection,
    AuthorityAssignment,
    CommunityVerification,
    Department,
    DuplicateMatch,
    HazardCategory,
    HazardReport,
    ReportImage,
    Role,
    User,
)

EXPECTED_TABLES = {
    "roles",
    "departments",
    "users",
    "refresh_tokens",
    "password_reset_tokens",
    "hazard_categories",
    "hazard_reports",
    "report_images",
    "ai_analyses",
    "ai_detections",
    "duplicate_matches",
    "community_verifications",
    "severity_records",
    "authority_assignments",
    "report_status_history",
    "notifications",
    "audit_logs",
}


def _ensure_role(db: Session, name: str = "citizen") -> Role:
    role = db.scalar(select(Role).where(Role.name == name))
    if role is None:
        role = Role(name=name)
        db.add(role)
        db.flush()
    return role


def _ensure_category(db: Session, code: str = "pothole") -> HazardCategory:
    category = db.scalar(select(HazardCategory).where(HazardCategory.code == code))
    if category is None:
        category = HazardCategory(
            code=code,
            name="Pothole",
            base_risk=Decimal("0.700"),
            ai_supported=False,
            is_active=True,
        )
        db.add(category)
        db.flush()
    return category


def _create_user(db: Session, role: Role, email: str) -> User:
    user = User(
        name="Test User",
        email=email,
        password_hash="not-a-real-hash",
        role_id=role.id,
    )
    db.add(user)
    db.flush()
    return user


def _create_report(
    db: Session,
    user: User,
    category: HazardCategory,
    lon: float = 73.8567,
    lat: float = 18.5204,
    status: str = "submitted",
) -> HazardReport:
    report = HazardReport(
        user_id=user.id,
        category_id=category.id,
        description="Deep pothole near main junction.",
        location=WKTElement(f"POINT({lon} {lat})", srid=4326),
        location_source="gps",
        status=status,
    )
    db.add(report)
    db.flush()
    return report


def test_all_17_tables_and_gist_index_exist(db_session: Session) -> None:
    inspector = inspect(db_session.get_bind())
    tables = set(inspector.get_table_names(schema="public"))
    assert EXPECTED_TABLES.issubset(tables)

    indexes = inspector.get_indexes("hazard_reports", schema="public")
    gist_indexes = [
        idx
        for idx in indexes
        if idx.get("column_names") == ["location"]
        and idx.get("dialect_options", {}).get("postgresql_using") == "gist"
    ]
    assert len(gist_indexes) == 1


def test_rejects_case_insensitive_duplicate_email(db_session: Session) -> None:
    role = _ensure_role(db_session)
    _create_user(db_session, role, "Citizen.One@Example.com")

    with pytest.raises(IntegrityError):
        _create_user(db_session, role, "citizen.one@example.com")


def test_rejects_second_vote_by_same_user(db_session: Session) -> None:
    role = _ensure_role(db_session)
    category = _ensure_category(db_session)
    reporter = _create_user(db_session, role, "reporter@example.com")
    voter = _create_user(db_session, role, "voter@example.com")
    report = _create_report(db_session, reporter, category)

    db_session.add(
        CommunityVerification(
            report_id=report.id,
            user_id=voter.id,
            vote="confirm",
            distance_m=12.5,
        )
    )
    db_session.flush()

    db_session.add(
        CommunityVerification(
            report_id=report.id,
            user_id=voter.id,
            vote="dispute",
            distance_m=15.0,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_rejects_self_duplicate_report(db_session: Session) -> None:
    role = _ensure_role(db_session)
    category = _ensure_category(db_session)
    user = _create_user(db_session, role, "selfdup@example.com")
    report = _create_report(db_session, user, category)

    report.duplicate_of_id = report.id
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_rejects_self_duplicate_match(db_session: Session) -> None:
    role = _ensure_role(db_session)
    category = _ensure_category(db_session)
    user = _create_user(db_session, role, "matchdup@example.com")
    report = _create_report(db_session, user, category)

    db_session.add(
        DuplicateMatch(
            report_id=report.id,
            candidate_id=report.id,
            distance_m=0.0,
            total_score=Decimal("0.9500"),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_rejects_invalid_status(db_session: Session) -> None:
    role = _ensure_role(db_session)
    category = _ensure_category(db_session)
    user = _create_user(db_session, role, "badstatus@example.com")

    with pytest.raises(IntegrityError):
        _create_report(db_session, user, category, status="not_a_real_status")


def test_rejects_second_active_assignment_for_report(db_session: Session) -> None:
    citizen_role = _ensure_role(db_session, "citizen")
    admin_role = _ensure_role(db_session, "admin")
    category = _ensure_category(db_session)
    reporter = _create_user(db_session, citizen_role, "assign_rep@example.com")
    admin = _create_user(db_session, admin_role, "assign_admin@example.com")
    dept = Department(name="Roads Department")
    db_session.add(dept)
    db_session.flush()
    report = _create_report(db_session, reporter, category)

    db_session.add(
        AuthorityAssignment(
            report_id=report.id,
            department_id=dept.id,
            assigned_by=admin.id,
            is_active=True,
        )
    )
    db_session.flush()

    # Inactive historical assignment for the same report is allowed.
    db_session.add(
        AuthorityAssignment(
            report_id=report.id,
            department_id=dept.id,
            assigned_by=admin.id,
            is_active=False,
            ended_at=datetime.now(UTC) - timedelta(days=1),
        )
    )
    db_session.flush()

    # A second active assignment must be rejected by the partial unique index.
    db_session.add(
        AuthorityAssignment(
            report_id=report.id,
            department_id=dept.id,
            assigned_by=admin.id,
            is_active=True,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_rejects_ai_detection_confidence_above_one(db_session: Session) -> None:
    role = _ensure_role(db_session)
    category = _ensure_category(db_session)
    user = _create_user(db_session, role, "aiuser@example.com")
    report = _create_report(db_session, user, category)

    image = ReportImage(
        report_id=report.id,
        storage_key="reports/test-image-1.jpg",
        mime_type="image/jpeg",
        size_bytes=1024,
        width=800,
        height=600,
        sha256="a" * 64,
    )
    db_session.add(image)
    db_session.flush()

    analysis = AIAnalysis(image_id=image.id, state="completed", verdict="match")
    db_session.add(analysis)
    db_session.flush()

    db_session.add(
        AIDetection(
            analysis_id=analysis.id,
            class_label="pothole",
            confidence=Decimal("1.0500"),
            x_min=0.1,
            y_min=0.1,
            x_max=0.5,
            y_max=0.5,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_st_dwithin_spatial_query(db_session: Session) -> None:
    role = _ensure_role(db_session)
    category = _ensure_category(db_session)
    user = _create_user(db_session, role, "geo@example.com")

    # Reference point: Pune (lat=18.5204, lon=73.8567)
    # ~30m north: +0.00027 deg latitude (~30 m)
    # ~500m north: +0.00450 deg latitude (~500 m)
    near_report = _create_report(db_session, user, category, lon=73.8567, lat=18.52067)
    far_report = _create_report(db_session, user, category, lon=73.8567, lat=18.52490)

    ref_point = WKTElement("POINT(73.8567 18.5204)", srid=4326)
    matched_ids = set(
        db_session.scalars(
            select(HazardReport.id).where(
                func.ST_DWithin(HazardReport.location, ref_point, 100.0)
            )
        ).all()
    )

    assert near_report.id in matched_ids
    assert far_report.id not in matched_ids
