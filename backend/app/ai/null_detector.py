"""Null detector implementation used when no trained AI model is configured."""

import numpy as np

from app.ai.base import DetectionResult, DetectorUnavailable, HazardDetector


class NullDetector(HazardDetector):
    """Honest default detector that always signals no model is available."""

    def __init__(self, reason: str = "No AI hazard detection model is configured.") -> None:
        self.reason = reason

    def detect(self, image: np.ndarray) -> DetectionResult:
        raise DetectorUnavailable(self.reason)
