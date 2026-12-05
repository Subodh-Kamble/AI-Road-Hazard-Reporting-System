"""Pytest fixtures enforcing real PostGIS test database usage and clean isolation."""

from collections.abc import Generator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.api.v1.deps import get_background_session_factory
from app.core.config import Settings, get_settings
from app.core.rate_limit import auth_rate_limiter
from app.database.session import get_db
from app.main import create_app

BACKEND_DIR = Path(__file__).resolve().parents[1]
TEST_SECRET_KEY = "test-only-secret-key-with-at-least-32-chars"


def _build_alembic_config(database_url: str) -> Config:
    """Create an Alembic Config bound to the specified test database URL."""
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


def get_validated_test_db_url() -> str:
    """Return TEST_DATABASE_URL and refuse to run if missing or equal to DATABASE_URL."""
    settings = get_settings()
    if not settings.TEST_DATABASE_URL:
        raise RuntimeError("TEST_DATABASE_URL must be configured to run database tests.")

    main_url = make_url(settings.DATABASE_URL)
    test_url = make_url(settings.TEST_DATABASE_URL)
    if test_url == main_url or (
        test_url.host == main_url.host
        and test_url.port == main_url.port
        and test_url.database == main_url.database
    ):
        raise RuntimeError(
            "Refusing to run tests: TEST_DATABASE_URL must point to a different database "
            "than DATABASE_URL."
        )
    return settings.TEST_DATABASE_URL


def pytest_configure(config: pytest.Config) -> None:
    """Guard early if TEST_DATABASE_URL is configured identically to DATABASE_URL."""
    try:
        settings = get_settings()
    except RuntimeError:
        return
    if settings.TEST_DATABASE_URL:
        main_url = make_url(settings.DATABASE_URL)
        test_url = make_url(settings.TEST_DATABASE_URL)
        if test_url == main_url or (
            test_url.host == main_url.host
            and test_url.port == main_url.port
            and test_url.database == main_url.database
        ):
            pytest.exit(
                "Refusing to run tests: TEST_DATABASE_URL equals DATABASE_URL.",
                returncode=1,
            )


@pytest.fixture(scope="session")
def test_db_url() -> str:
    """Validated PostGIS test database URL."""
    return get_validated_test_db_url()


@pytest.fixture(scope="session")
def test_engine(test_db_url: str) -> Generator[Engine, None, None]:
    """Ensure the test database is migrated to head and provide a SQLAlchemy Engine."""
    cfg = _build_alembic_config(test_db_url)
    command.upgrade(cfg, "head")
    engine = create_engine(test_db_url, pool_pre_ping=True, echo=False)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def db_session(test_engine: Engine) -> Generator[Session, None, None]:
    """Provide a transactional database session rolled back after each test."""
    connection = test_engine.connect()
    transaction = connection.begin()
    testing_session_factory = sessionmaker(
        bind=connection,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )
    session = testing_session_factory()
    session.begin_nested()

    @event.listens_for(session, "after_transaction_end")
    def restart_savepoint(sess: Session, trans: object) -> None:
        if getattr(trans, "nested", False) and not getattr(trans._parent, "nested", False):
            sess.begin_nested()

    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture(autouse=True)
def reset_auth_rate_limiter() -> Generator[None, None, None]:
    """Reset the in-memory auth rate limiter between tests."""
    auth_rate_limiter.reset()
    yield
    auth_rate_limiter.reset()


@pytest.fixture
def app_settings(test_db_url: str) -> Settings:
    """Settings configured to target the test database."""
    base = get_settings()
    return Settings(
        APP_ENV="test",
        DEBUG=True,
        DATABASE_URL=test_db_url,
        TEST_DATABASE_URL=test_db_url,
        SECRET_KEY=TEST_SECRET_KEY,
        CORS_ORIGINS=base.CORS_ORIGINS,
        LOG_LEVEL=base.LOG_LEVEL,
        _env_file=None,
    )


@pytest.fixture
def client(
    app_settings: Settings,
    db_session: Session,
) -> Generator[TestClient, None, None]:
    """FastAPI TestClient backed by the rolled-back PostGIS test session."""
    app = create_app(settings=app_settings)

    def _override_get_db() -> Generator[Session, None, None]:
        yield db_session

    def _override_bg_factory() -> sessionmaker[Session]:
        return sessionmaker(
            bind=db_session.get_bind(),
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        )

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_background_session_factory] = _override_bg_factory
    with TestClient(
        app,
        base_url="https://testserver",
        raise_server_exceptions=False,
    ) as test_client:
        yield test_client
    app.dependency_overrides.clear()
