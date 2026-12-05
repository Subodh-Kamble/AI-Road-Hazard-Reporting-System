"""Typed application settings loaded from environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, ValidationError, field_validator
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
    SECRET_KEY: str
    JWT_ALGORITHM: Literal["HS256"] = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=15, ge=1)
    REFRESH_TOKEN_EXPIRE_DAYS: int = Field(default=7, ge=1)
    PASSWORD_RESET_TOKEN_EXPIRE_MINUTES: int = Field(default=30, ge=1)
    RATE_LIMIT_AUTH_PER_MINUTE: int = Field(default=5, ge=1)
    FRONTEND_URL: str = "http://localhost:5173"

    SMTP_HOST: str | None = None
    SMTP_PORT: int = Field(default=587, ge=1, le=65535)
    SMTP_USER: str | None = None
    SMTP_PASSWORD: str | None = None
    SMTP_FROM_EMAIL: str | None = None
    SMTP_USE_TLS: bool = True

    UPLOAD_DIR: str = "./uploads"
    MAX_IMAGE_MB: int = Field(default=8, ge=1)
    MAX_IMAGE_PIXELS: int = Field(default=40_000_000, ge=1)
    REPORT_SUBMISSIONS_PER_24H: int = Field(default=10, ge=1)

    AI_DETECTOR: str = "none"
    AI_CONFIDENCE_THRESHOLD: float = Field(default=0.40, ge=0.0, le=1.0)
    AI_BLUR_LAPLACIAN_THRESHOLD: float = Field(default=100.0, ge=0.0)
    AI_DARK_MEAN_THRESHOLD: float = Field(default=40.0, ge=0.0, le=255.0)
    AI_BRIGHT_MEAN_THRESHOLD: float = Field(default=220.0, ge=0.0, le=255.0)
    AI_REPROCESS_STALE_MINUTES: int = Field(default=10, ge=1)

    DUPLICATE_RADIUS_M: float = Field(default=50.0, gt=0.0)
    DUPLICATE_WINDOW_DAYS: int = Field(default=90, ge=1)
    DUPLICATE_THRESHOLD: float = Field(default=0.75, ge=0.0, le=1.0)
    DUPLICATE_WEIGHT_DISTANCE: float = Field(default=0.40, ge=0.0, le=1.0)
    DUPLICATE_WEIGHT_IMAGE: float = Field(default=0.35, ge=0.0, le=1.0)
    DUPLICATE_WEIGHT_CATEGORY: float = Field(default=0.15, ge=0.0, le=1.0)
    DUPLICATE_WEIGHT_TIME: float = Field(default=0.10, ge=0.0, le=1.0)

    VERIFICATION_ELIGIBLE_STATUSES: Annotated[list[str], NoDecode] = [
        "submitted",
        "under_review",
        "verified",
    ]
    VERIFICATION_RADIUS_M: float = Field(default=200.0, gt=0.0)
    VERIFICATION_MIN_ACCOUNT_AGE_MINUTES: int = Field(default=10, ge=0)
    VERIFICATION_MAX_VOTES_PER_24H: int = Field(default=20, ge=1)

    PRIORITY_RULES_PATH: str | None = None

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

    @field_validator("SECRET_KEY")
    @classmethod
    def validate_secret_key(cls, value: str) -> str:
        """Ensure SECRET_KEY is at least 32 characters long."""
        cleaned = value.strip()
        if len(cleaned) < 32:
            raise ValueError("SECRET_KEY must be at least 32 characters long.")
        return cleaned

    @field_validator("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM_EMAIL", mode="before")
    @classmethod
    def empty_str_to_none(cls, value: Any) -> Any:
        """Treat empty string SMTP values as None."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("LOG_LEVEL", mode="before")
    @classmethod
    def normalize_log_level(cls, value: Any) -> Any:
        """Normalize log level string to uppercase."""
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("UPLOAD_DIR")
    @classmethod
    def validate_upload_dir(cls, value: str) -> str:
        """Ensure UPLOAD_DIR is non-empty."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("UPLOAD_DIR must not be empty.")
        return cleaned

    @property
    def upload_dir_path(self) -> Path:
        """Resolve UPLOAD_DIR relative to backend/ when not already absolute."""
        path = Path(self.UPLOAD_DIR)
        if not path.is_absolute():
            path = BACKEND_DIR / path
        return path.resolve()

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

    @field_validator("VERIFICATION_ELIGIBLE_STATUSES", mode="before")
    @classmethod
    def parse_eligible_statuses(cls, value: Any) -> list[str]:
        """Parse comma-separated or list statuses allowed for community verification."""
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                import json

                parsed = json.loads(raw)
                if not isinstance(parsed, list):
                    raise ValueError("VERIFICATION_ELIGIBLE_STATUSES JSON value must be a list.")
                items = [str(item).strip().lower() for item in parsed if str(item).strip()]
            else:
                items = [item.strip().lower() for item in raw.split(",") if item.strip()]
        elif isinstance(value, list):
            items = [str(item).strip().lower() for item in value if str(item).strip()]
        else:
            raise ValueError(
                "VERIFICATION_ELIGIBLE_STATUSES must be a list or comma-separated string."
            )
        if not items:
            raise ValueError("VERIFICATION_ELIGIBLE_STATUSES must not be empty.")
        return items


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
