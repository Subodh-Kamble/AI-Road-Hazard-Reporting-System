"""Factory for selecting the configured HazardDetector implementation."""

from app.ai.base import HazardDetector
from app.ai.null_detector import NullDetector
from app.core.config import Settings, get_settings


def get_detector(settings: Settings | None = None) -> HazardDetector:
    """Instantiate the configured HazardDetector without inventing fake detections."""
    resolved = settings or get_settings()
    detector_name = resolved.AI_DETECTOR.strip().lower()

    if detector_name in ("", "none"):
        return NullDetector()

    return NullDetector(
        reason=f"Configured AI detector '{resolved.AI_DETECTOR}' is not installed or available."
    )
