"""AI hazard detection contract, quality assessment, and detector factory."""

from app.ai.base import Detection, DetectionResult, DetectorUnavailable, HazardDetector
from app.ai.factory import get_detector
from app.ai.null_detector import NullDetector
from app.ai.preprocessing import assess_image_quality, decode_image_bytes

__all__ = [
    "Detection",
    "DetectionResult",
    "DetectorUnavailable",
    "HazardDetector",
    "NullDetector",
    "assess_image_quality",
    "decode_image_bytes",
    "get_detector",
]
