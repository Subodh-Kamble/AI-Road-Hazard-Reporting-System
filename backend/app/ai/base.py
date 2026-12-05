"""Abstract HazardDetector interface and detection result data types."""

from abc import ABC, abstractmethod
from dataclasses import dataclass

import numpy as np


class DetectorUnavailable(Exception):
    """Raised when no AI detector model is configured or available."""


@dataclass(frozen=True, slots=True)
class Detection:
    """Single normalized object detection returned by a HazardDetector."""

    class_label: str
    confidence: float
    x_min: float
    y_min: float
    x_max: float
    y_max: float


@dataclass(frozen=True, slots=True)
class DetectionResult:
    """Complete inference output returned by a HazardDetector."""

    model_name: str
    model_version: str
    detections: list[Detection]
    inference_ms: int


class HazardDetector(ABC):
    """Contract implemented by all road hazard object detectors."""

    @abstractmethod
    def detect(self, image: np.ndarray) -> DetectionResult:
        """Run hazard detection on a decoded BGR image array."""
