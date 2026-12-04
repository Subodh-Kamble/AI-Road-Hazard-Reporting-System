"""Liveness and readiness health check endpoints."""

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import ServiceUnavailableError
from app.database.session import get_db
from app.schemas.common import HealthResponse, ReadinessResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse, summary="Liveness check")
def health_check() -> HealthResponse:
    """Return service status and version without querying the database."""
    settings = get_settings()
    return HealthResponse(status="ok", version=settings.APP_VERSION)


@router.get("/health/ready", response_model=ReadinessResponse, summary="Readiness check")
def readiness_check(db: Session = Depends(get_db)) -> ReadinessResponse:
    """Verify PostgreSQL connectivity and PostGIS availability."""
    try:
        db.execute(text("SELECT 1"))
        postgis_version = db.execute(text("SELECT PostGIS_Version()")).scalar_one_or_none()
    except Exception:
        raise ServiceUnavailableError(
            message="Database or PostGIS is unavailable.",
        ) from None

    if not postgis_version:
        raise ServiceUnavailableError(
            message="PostGIS extension is not available.",
        )

    return ReadinessResponse(
        status="ready",
        database="ok",
        postgis=str(postgis_version),
    )
