"""Tests for central status_service.transition state machine and actor/remark rules."""

import uuid

import pytest
from geoalchemy2 import WKTElement
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import (
    ForbiddenError,
    InvalidTransitionError,
    ValidationError,
)
from app.models.auth import Department, Role, User
from app.models.hazard import HazardCategory, HazardReport
from app.models.workflow import AuthorityAssignment, ReportStatusHistory
from app.seed import seed_database
from app.services import status_service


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
        password_hash="not-used-in-unit-test",
        role_id=role.id,
        department_id=department_id,
        is_active=True,
    )
    db.add(user)
    db.flush()
    return user


def _make_report(db: Session, owner: User, category: HazardCategory) -> HazardReport:
    report = HazardReport(
        user_id=owner.id,
        category_id=category.id,
        description="Damaged road surface near bus stop.",
        location=WKTElement("POINT(73.8567 18.5204)", srid=4326),
        location_source="gps",
    )
    db.add(report)
    db.flush()
    db.add(
        ReportStatusHistory(
            report_id=report.id,
            from_status=None,
            to_status="submitted",
            changed_by=owner.id,
        )
    )
    db.commit()
    return report


def test_all_allowed_transitions_remarks_and_resolved_at(db_session: Session) -> None:
    seed_database(db_session)
    dept_a = Department(name="Roads A")
    db_session.add(dept_a)
    db_session.flush()

    citizen = _make_user(db_session, role_name="citizen", email="st_cit@example.com")
    admin = _make_user(db_session, role_name="admin", email="st_admin@example.com")
    assignee = _make_user(
        db_session,
        role_name="authority",
        email="st_auth@example.com",
        department_id=dept_a.id,
    )
    dept_peer = _make_user(
        db_session,
        role_name="authority",
        email="st_peer@example.com",
        department_id=dept_a.id,
    )
    cat = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert cat is not None

    report = _make_report(db_session, citizen, cat)

    # 1. submitted -> under_review (admin)
    status_service.transition(report, "under_review", admin)
    assert report.status == "under_review"

    # 2. under_review -> verified (admin)
    status_service.transition(report, "verified", admin)
    assert report.status == "verified"

    # 3. verified -> assigned (admin), plus active assignment with named assignee
    assignment = AuthorityAssignment(
        report_id=report.id,
        department_id=dept_a.id,
        assignee_id=assignee.id,
        assigned_by=admin.id,
        is_active=True,
    )
    db_session.add(assignment)
    db_session.flush()
    status_service.transition(report, "assigned", admin)
    assert report.status == "assigned"

    # 4. assigned -> verified (admin bounce back)
    status_service.transition(report, "verified", admin)
    assert report.status == "verified"
    status_service.transition(report, "assigned", admin)

    # 5. assigned -> in_progress (named assignee allowed, peer blocked when named)
    with pytest.raises(ForbiddenError):
        status_service.transition(report, "in_progress", dept_peer)
    status_service.transition(report, "in_progress", assignee)
    assert report.status == "in_progress"

    # 6. in_progress -> assigned (admin reassign)
    status_service.transition(report, "assigned", admin)
    assert report.status == "assigned"

    # Clear named assignee -> any authority user in dept_a is now eligible assignee
    assignment.assignee_id = None
    db_session.commit()
    status_service.transition(report, "in_progress", dept_peer)
    assert report.status == "in_progress"

    # 7. in_progress -> resolved (assignee; remarks required; sets resolved_at)
    with pytest.raises(ValidationError):
        status_service.transition(report, "resolved", dept_peer, "   ")
    status_service.transition(report, "resolved", dept_peer, "Pothole patched and compacted.")
    assert report.status == "resolved"
    assert report.resolved_at is not None

    # 8. resolved -> under_review (admin reopen; remarks required; clears resolved_at)
    with pytest.raises(ValidationError):
        status_service.transition(report, "under_review", admin, None)
    status_service.transition(report, "under_review", admin, "Reopened after citizen feedback.")
    assert report.status == "under_review"
    assert report.resolved_at is None

    # 9. under_review -> rejected (admin; remarks required) -> under_review (reopen)
    with pytest.raises(ValidationError):
        status_service.transition(report, "rejected", admin, "")
    status_service.transition(report, "rejected", admin, "Duplicate report.")
    assert report.status == "rejected"
    with pytest.raises(ValidationError):
        status_service.transition(report, "under_review", admin, None)
    status_service.transition(report, "under_review", admin, "Reopened with new evidence.")
    assert report.status == "under_review"

    # 10. verified -> rejected (admin; remarks required)
    status_service.transition(report, "verified", admin)
    with pytest.raises(ValidationError):
        status_service.transition(report, "rejected", admin, None)
    status_service.transition(report, "rejected", admin, "Already fixed by utility crew.")
    assert report.status == "rejected"


@pytest.mark.parametrize(
    ("start_status", "target_status"),
    [
        ("submitted", "verified"),
        ("submitted", "resolved"),
        ("under_review", "assigned"),
        ("verified", "in_progress"),
        ("assigned", "resolved"),
        ("resolved", "resolved"),
        ("rejected", "verified"),
    ],
)
def test_forbidden_transitions_raise_409_invalid_transition(
    db_session: Session,
    start_status: str,
    target_status: str,
) -> None:
    seed_database(db_session)
    citizen = _make_user(db_session, role_name="citizen", email=f"f_{target_status}@example.com")
    admin = _make_user(db_session, role_name="admin", email=f"fa_{target_status}@example.com")
    cat = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert cat is not None
    report = _make_report(db_session, citizen, cat)
    report.status = start_status
    db_session.commit()

    with pytest.raises(InvalidTransitionError) as exc_info:
        status_service.transition(report, target_status, admin, "Testing invalid transition")
    assert exc_info.value.status_code == 409
    assert exc_info.value.default_code == "INVALID_TRANSITION"


def test_wrong_actor_roles_raise_403(db_session: Session) -> None:
    seed_database(db_session)
    dept_a = Department(name="Dept Lock A")
    dept_b = Department(name="Dept Lock B")
    db_session.add_all([dept_a, dept_b])
    db_session.flush()

    citizen = _make_user(db_session, role_name="citizen", email="wa_cit@example.com")
    admin = _make_user(db_session, role_name="admin", email="wa_admin@example.com")
    auth_a = _make_user(
        db_session, role_name="authority", email="wa_a@example.com", department_id=dept_a.id
    )
    auth_b = _make_user(
        db_session, role_name="authority", email="wa_b@example.com", department_id=dept_b.id
    )
    cat = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert cat is not None
    report = _make_report(db_session, citizen, cat)

    # Citizen and authority cannot perform admin triage transition
    with pytest.raises(ForbiddenError):
        status_service.transition(report, "under_review", citizen)
    with pytest.raises(ForbiddenError):
        status_service.transition(report, "under_review", auth_a)

    status_service.transition(report, "under_review", admin)
    status_service.transition(report, "verified", admin)
    db_session.add(
        AuthorityAssignment(
            report_id=report.id,
            department_id=dept_a.id,
            assignee_id=None,
            assigned_by=admin.id,
            is_active=True,
        )
    )
    db_session.flush()
    status_service.transition(report, "assigned", admin)

    # Admin, citizen, and wrong-department authority cannot move assigned -> in_progress
    for wrong_actor in (citizen, admin, auth_b):
        with pytest.raises(ForbiddenError):
            status_service.transition(report, "in_progress", wrong_actor)

    # Assigned department authority succeeds
    status_service.transition(report, "in_progress", auth_a)
    assert report.status == "in_progress"
