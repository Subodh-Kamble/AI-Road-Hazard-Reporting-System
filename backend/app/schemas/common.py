"""Common response schemas for health, pagination, and standardized errors."""

from typing import Any

from pydantic import BaseModel


class ErrorDetail(BaseModel):
    """Standard API error body."""

    code: str
    message: str
    details: Any = None
    request_id: str


class ErrorResponse(BaseModel):
    """Standard API error envelope."""

    error: ErrorDetail


class HealthResponse(BaseModel):
    """Liveness health check response."""

    status: str
    version: str


class ReadinessResponse(BaseModel):
    """Readiness health check response including database and PostGIS status."""

    status: str
    database: str
    postgis: str


class PaginatedResponse[T](BaseModel):
    """Standard paginated collection envelope."""

    items: list[T]
    total: int
    page: int
    page_size: int
