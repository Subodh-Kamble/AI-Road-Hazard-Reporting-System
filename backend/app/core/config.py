"""Typed application settings loaded from environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import ValidationError, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Application runtime and database configuration."""

    APP_NAME: str = "AI-Based Road Hazard Reporting and Verification System"
    APP_VERSION: str = "0.1.0"
    API_V1_PREFIX: str = "/api/v1"

    APP_ENV: Literal["development", "test", "staging", "production"] = "development"
    DEBUG: bool = False
    DATABASE_URL: str
    TEST_DATABASE_URL: str | None = None
    CORS_ORIGINS: Annotated[list[str], NoDecode] = [
        "http://localhost:3000",
        "http://localhost:5173",
    ]
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @field_validator("DATABASE_URL")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        """Ensure DATABASE_URL is a non-empty PostgreSQL connection URL."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("DATABASE_URL must not be empty.")
        if not cleaned.startswith(("postgresql://", "postgresql+psycopg://")):
            raise ValueError("DATABASE_URL must use a postgresql or postgresql+psycopg scheme.")
        return cleaned

    @field_validator("TEST_DATABASE_URL")
    @classmethod
    def validate_test_database_url(cls, value: str | None) -> str | None:
        """Ensure TEST_DATABASE_URL, when provided, uses a PostgreSQL scheme."""
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not cleaned.startswith(("postgresql://", "postgresql+psycopg://")):
            raise ValueError(
                "TEST_DATABASE_URL must use a postgresql or postgresql+psycopg scheme."
            )
        return cleaned

    @field_validator("LOG_LEVEL", mode="before")
    @classmethod
    def normalize_log_level(cls, value: Any) -> Any:
        """Normalize log level string to uppercase."""
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: Any) -> list[str]:
        """Parse comma-separated or list CORS origins and forbid wildcards."""
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                import json

                parsed = json.loads(raw)
                if not isinstance(parsed, list):
                    raise ValueError("CORS_ORIGINS JSON value must be a list.")
                origins = [str(item).strip() for item in parsed if str(item).strip()]
            else:
                origins = [item.strip() for item in raw.split(",") if item.strip()]
        elif isinstance(value, list):
            origins = [str(item).strip() for item in value if str(item).strip()]
        else:
            raise ValueError("CORS_ORIGINS must be a list or comma-separated string.")

        if "*" in origins:
            raise ValueError(
                "Wildcard '*' is not allowed in CORS_ORIGINS when credentials are enabled."
            )
        return origins


@lru_cache
def get_settings() -> Settings:
    """Load and cache application settings, raising a clear startup error if invalid."""
    try:
        return Settings()
    except ValidationError as exc:
        missing_or_invalid = ", ".join(
            ".".join(str(part) for part in err.get("loc", ()))
            for err in exc.errors()
        )
        raise RuntimeError(
            f"Application configuration error. Missing or invalid settings: {missing_or_invalid}."
        ) from None
