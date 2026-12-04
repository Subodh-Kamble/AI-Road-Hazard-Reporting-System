"""Tests for typed application configuration loading and validation."""

import pytest
from pydantic import ValidationError

from app.core.config import Settings, get_settings


def test_settings_load_valid_values() -> None:
    settings = Settings(
        APP_ENV="development",
        DEBUG=True,
        DATABASE_URL="postgresql+psycopg://user:pass@127.0.0.1:5432/roadhazard",
        TEST_DATABASE_URL="postgresql+psycopg://user:pass@127.0.0.1:5432/roadhazard_test",
        CORS_ORIGINS="http://localhost:3000, https://example.org",
        LOG_LEVEL="debug",
        _env_file=None,
    )
    assert settings.APP_ENV == "development"
    assert settings.DEBUG is True
    assert settings.LOG_LEVEL == "DEBUG"
    assert settings.CORS_ORIGINS == ["http://localhost:3000", "https://example.org"]


def test_settings_missing_database_url_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None)
    assert "DATABASE_URL" in str(exc_info.value)


def test_get_settings_fails_clearly_when_required_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get_settings.cache_clear()
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(
        Settings,
        "model_config",
        {**Settings.model_config, "env_file": None},
    )
    try:
        with pytest.raises(RuntimeError, match="DATABASE_URL"):
            get_settings()
    finally:
        get_settings.cache_clear()


def test_settings_rejects_wildcard_cors() -> None:
    with pytest.raises(ValidationError, match="Wildcard"):
        Settings(
            DATABASE_URL="postgresql+psycopg://user:pass@127.0.0.1:5432/roadhazard",
            CORS_ORIGINS="*",
            _env_file=None,
        )


def test_settings_rejects_non_postgresql_url() -> None:
    with pytest.raises(ValidationError, match="postgresql"):
        Settings(
            DATABASE_URL="sqlite:///./local.db",
            _env_file=None,
        )
