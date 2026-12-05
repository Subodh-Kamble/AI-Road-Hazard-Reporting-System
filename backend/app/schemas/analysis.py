"""Pydantic v2 schemas for AI image analyses and object detections."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict


class AIDetectionOut(BaseModel):
    """Normalized bounding-box detection produced by an AI analysis."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    class_label: str
    confidence: Decimal
    x_min: float
    y_min: float
    x_max: float
    y_max: float
    created_at: datetime


class ImageAnalysisOut(BaseModel):
    """AI analysis state, quality flags, verdict, and detections for one report image."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    image_id: uuid.UUID
    state: str
    verdict: str | None = None
    model_name: str | None = None
    model_version: str | None = None
    quality_flags: dict[str, Any] | None = None
    inference_ms: int | None = None
    error_message: str | None = None
    detections: list[AIDetectionOut]
    created_at: datetime
    updated_at: datetime


class ReportAnalysisOut(BaseModel):
    """Latest AI analysis summary across all images belonging to a hazard report."""

    report_id: uuid.UUID
    analyses: list[ImageAnalysisOut]


class AnalysisRerunResponse(BaseModel):
    """Response confirming an admin-triggered AI analysis rerun was queued."""

    message: str
    report_id: uuid.UUID
