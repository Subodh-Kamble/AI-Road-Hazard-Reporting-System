"""Tests for standardized error envelope, request ID middleware, and session rollback."""

import logging

import pytest
from fastapi import Query
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
    UnauthorizedError,
    ValidationError,
)
from app.database import session as db_session_module
from app.main import create_app


def _make_test_client(app_settings: Settings) -> tuple[TestClient, object]:
    app = create_app(settings=app_settings)

    @app.get("/_test/validate")
    def _validate_endpoint(limit: int = Query(..., ge=1)) -> dict[str, int]:
        return {"limit": limit}

    @app.get("/_test/boom")
    def _boom_endpoint() -> dict[str, str]:
        raise RuntimeError("SELECT * FROM users WHERE password='postgresql://u:p@host/db'")

    @app.get("/_test/app-error/{kind}")
    def _app_error_endpoint(kind: str) -> None:
        mapping = {
            "not_found": NotFoundError("Report missing"),
            "conflict": ConflictError("Duplicate entry"),
            "forbidden": ForbiddenError("Access denied"),
            "unauthorized": UnauthorizedError("Invalid token"),
            "validation": ValidationError("Bad payload", details={"field": "location"}),
            "unavailable": ServiceUnavailableError("Downstream offline"),
        }
        raise mapping[kind]

    return TestClient(app, raise_server_exceptions=False), app


def test_404_unknown_route_error_format(app_settings: Settings) -> None:
    client, _ = _make_test_client(app_settings)
    with client:
        response = client.get("/api/v1/does-not-exist")

    assert response.status_code == 404
    body = response.json()
    assert set(body.keys()) == {"error"}
    assert body["error"]["code"] == "NOT_FOUND"
    assert body["error"]["details"] is None
    assert body["error"]["request_id"] == response.headers["X-Request-ID"]


def test_422_validation_error_format(app_settings: Settings) -> None:
    client, _ = _make_test_client(app_settings)
    with client:
        response = client.get("/_test/validate?limit=0")

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert isinstance(body["error"]["details"], list)
    assert body["error"]["request_id"] == response.headers["X-Request-ID"]


def test_500_unhandled_error_hides_internals(
    app_settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, _ = _make_test_client(app_settings)
    with caplog.at_level(logging.ERROR), client:
        response = client.get("/_test/boom", headers={"X-Request-ID": "req-test-500"})

    assert response.status_code == 500
    assert response.headers["X-Request-ID"] == "req-test-500"
    body = response.json()
    assert body == {
        "error": {
            "code": "INTERNAL_SERVER_ERROR",
            "message": "An unexpected internal error occurred.",
            "details": None,
            "request_id": "req-test-500",
        }
    }
    assert "postgresql://" not in response.text
    assert "Traceback" not in response.text
    assert "postgresql://" not in caplog.text
    assert "Traceback" not in caplog.text


@pytest.mark.parametrize(
    ("kind", "expected_status", "expected_code"),
    [
        ("not_found", 404, "NOT_FOUND"),
        ("conflict", 409, "CONFLICT"),
        ("forbidden", 403, "FORBIDDEN"),
        ("unauthorized", 401, "UNAUTHORIZED"),
        ("validation", 422, "VALIDATION_ERROR"),
        ("unavailable", 503, "SERVICE_UNAVAILABLE"),
    ],
)
def test_app_error_subclasses(
    app_settings: Settings,
    kind: str,
    expected_status: int,
    expected_code: str,
) -> None:
    client, _ = _make_test_client(app_settings)
    with client:
        response = client.get(f"/_test/app-error/{kind}")

    assert response.status_code == expected_status
    body = response.json()
    assert body["error"]["code"] == expected_code
    assert body["error"]["request_id"] == response.headers["X-Request-ID"]


def test_get_db_rolls_back_and_closes_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []

    class _FakeSession:
        def rollback(self) -> None:
            events.append("rollback")

        def close(self) -> None:
            events.append("close")

    monkeypatch.setattr(db_session_module, "get_session_factory", lambda: _FakeSession)

    gen = db_session_module.get_db()
    next(gen)
    with pytest.raises(RuntimeError):
        gen.throw(RuntimeError("boom"))

    assert events == ["rollback", "close"]
