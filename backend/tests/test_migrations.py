"""Tests for Alembic migration lifecycle and metadata parity."""

from alembic import command
from sqlalchemy import create_engine, inspect, text

from tests.conftest import _build_alembic_config


def test_migrations_upgrade_downgrade_upgrade_and_check(test_db_url: str) -> None:
    cfg = _build_alembic_config(test_db_url)
    engine = create_engine(test_db_url, pool_pre_ping=True, echo=False)
    try:
        command.upgrade(cfg, "head")
        command.downgrade(cfg, "base")

        inspector = inspect(engine)
        remaining_tables = set(inspector.get_table_names(schema="public"))
        assert "hazard_reports" not in remaining_tables
        assert "users" not in remaining_tables

        with engine.connect() as conn:
            has_postgis = conn.execute(
                text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'postgis')")
            ).scalar_one()
        assert has_postgis is True

        command.upgrade(cfg, "head")
        command.check(cfg)
    finally:
        engine.dispose()
