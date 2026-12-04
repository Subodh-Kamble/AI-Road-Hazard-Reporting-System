"""Tests for liveness and readiness health check endpoints."""

from collections.abc import Generator

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.database.session import get_db
from app.main import create_app


def test_liveness_health_does_not_touch_db(app_settings: Settings) -> None:
    app = create_app(settings=app_settings)

    def _broken_db() -> Generator[Session, None, None]:
        raise AssertionError("Liveness endpoint must not access the database")
        yield  # pragma: no cover

    app.dependency_overrides[get_db] = _broken_db
    with TestClient(app) as client:
        response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": "0.1.0"}
    assert "X-Request-ID" in response.headers


def test_readiness_health_succeeds_with_postgis(client: TestClient) -> None:
    response = client.get("/api/v1/health/ready")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["database"] == "ok"
    assert body["postgis"]
    assert "X-Request-ID" in response.headers


def test_readiness_health_returns_503_when_db_check_fails(app_settings: Settings) -> None:
    app = create_app(settings=app_settings)

    class _FailingSession:
        def execute(self, *_args: object, **_kwargs: object) -> object:
            raise RuntimeError("postgresql://secret_user:secret_pass@127.0.0.1:5432/db down")

    def _failing_db() -> Generator[object, None, None]:
        yield _FailingSession()

    app.dependency_overrides[get_db] = _failing_db
    with TestClient(app, raise_server_exceptions=False) as test_client:
        response = test_client.get("/api/v1/health/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "SERVICE_UNAVAILABLE"
    assert body["error"]["details"] is None
    assert body["error"]["request_id"] == response.headers["X-Request-ID"]
    assert "secret_pass" not in response.text
    assert "postgresql://" not in response.text


def test_swagger_docs_available(client: TestClient) -> None:
    response = client.get("/docs")
    assert response.status_code == 200
