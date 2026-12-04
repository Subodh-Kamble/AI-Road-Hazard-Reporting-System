"""Tests for idempotent database seeding."""

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import HazardCategory, Role, User
from app.seed import SEED_CATEGORIES, SEED_ROLES, seed_database


def test_seed_is_idempotent_and_preserves_admin_edits(db_session: Session) -> None:
    first_result = seed_database(db_session)
    assert first_result["roles_added"] == len(SEED_ROLES)
    assert first_result["categories_added"] == len(SEED_CATEGORIES)

    roles = db_session.scalars(select(Role)).all()
    assert {r.name for r in roles} == set(SEED_ROLES)

    categories = {c.code: c for c in db_session.scalars(select(HazardCategory)).all()}
    assert set(categories.keys()) == {str(item["code"]) for item in SEED_CATEGORIES}
    assert categories["pothole"].base_risk == Decimal("0.700")
    assert categories["damaged_traffic_signal"].base_risk == Decimal("0.850")
    assert categories["fallen_utility_pole"].base_risk == Decimal("1.000")
    assert all(not c.ai_supported for c in categories.values())

    # Simulate an admin customizing a category after initial seed.
    categories["pothole"].base_risk = Decimal("0.900")
    categories["pothole"].ai_supported = True
    db_session.flush()

    second_result = seed_database(db_session)
    assert second_result == {"roles_added": 0, "categories_added": 0}

    db_session.expire_all()
    pothole = db_session.scalar(select(HazardCategory).where(HazardCategory.code == "pothole"))
    assert pothole is not None
    assert pothole.base_risk == Decimal("0.900")
    assert pothole.ai_supported is True

    # Seed must never create users.
    users = db_session.scalars(select(User)).all()
    assert users == []
