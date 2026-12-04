"""Idempotent database seed script for roles and hazard categories."""

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.session import get_session_factory
from app.models.auth import Role
from app.models.hazard import HazardCategory

SEED_ROLES: tuple[str, ...] = ("citizen", "authority", "admin")

SEED_CATEGORIES: tuple[dict[str, object], ...] = (
    {
        "code": "pothole",
        "name": "Pothole",
        "description": "Surface depression or cavity in the roadway.",
        "base_risk": Decimal("0.700"),
    },
    {
        "code": "damaged_road",
        "name": "Damaged Road",
        "description": "Cracked, uneven, or deteriorated road surface.",
        "base_risk": Decimal("0.600"),
    },
    {
        "code": "waterlogging",
        "name": "Waterlogging",
        "description": "Standing water obstructing road lanes or pedestrian crossings.",
        "base_risk": Decimal("0.700"),
    },
    {
        "code": "broken_streetlight",
        "name": "Broken Streetlight",
        "description": "Non-functioning or damaged roadway lighting pole.",
        "base_risk": Decimal("0.500"),
    },
    {
        "code": "damaged_traffic_signal",
        "name": "Damaged Traffic Signal",
        "description": "Malfunctioning or physically damaged traffic signal.",
        "base_risk": Decimal("0.850"),
    },
    {
        "code": "fallen_utility_pole",
        "name": "Fallen Utility Pole",
        "description": "Downed utility pole or cables obstructing the roadway.",
        "base_risk": Decimal("1.000"),
    },
    {
        "code": "other",
        "name": "Other",
        "description": "Other road safety hazard not covered by specific categories.",
        "base_risk": Decimal("0.400"),
    },
)


def seed_database(db: Session) -> dict[str, int]:
    """Insert missing default roles and hazard categories without overwriting existing rows."""
    existing_roles = set(db.scalars(select(Role.name)).all())
    roles_added = 0
    for role_name in SEED_ROLES:
        if role_name not in existing_roles:
            db.add(Role(name=role_name))
            roles_added += 1

    existing_categories = set(db.scalars(select(HazardCategory.code)).all())
    categories_added = 0
    for item in SEED_CATEGORIES:
        code = str(item["code"])
        if code not in existing_categories:
            db.add(
                HazardCategory(
                    code=code,
                    name=str(item["name"]),
                    description=str(item["description"]),
                    base_risk=item["base_risk"],
                    ai_supported=False,
                    is_active=True,
                )
            )
            categories_added += 1

    db.commit()
    return {"roles_added": roles_added, "categories_added": categories_added}


def main() -> None:
    """CLI entrypoint: python -m app.seed."""
    session_factory = get_session_factory()
    with session_factory() as db:
        result = seed_database(db)
    print(
        f"Seed complete: roles_added={result['roles_added']}, "
        f"categories_added={result['categories_added']}"
    )


if __name__ == "__main__":
    main()
