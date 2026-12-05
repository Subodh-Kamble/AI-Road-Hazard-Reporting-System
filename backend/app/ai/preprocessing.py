"""Image decoding and non-blocking visual quality checks using OpenCV."""

from typing import Any

import cv2
import numpy as np

from app.core.config import Settings, get_settings


def decode_image_bytes(data: bytes) -> np.ndarray:
    """Decode encoded image bytes (JPEG/PNG/WebP) into a BGR numpy array."""
    if not data:
        raise ValueError("Image data is empty.")
    arr = np.frombuffer(data, dtype=np.uint8)
    image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if image is None or image.size == 0:
        raise ValueError("Failed to decode image bytes.")
    return image


def assess_image_quality(
    image: np.ndarray,
    *,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Compute blur (Laplacian variance) and brightness quality flags.

    Quality checks are advisory flags only and never reject a report.
    """
    resolved = settings or get_settings()

    if image.ndim == 2:
        gray = image
    elif image.shape[2] == 4:
        gray = cv2.cvtColor(image, cv2.COLOR_BGRA2GRAY)
    else:
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)

    laplacian_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    mean_brightness = float(np.mean(gray))

    return {
        "is_blurry": laplacian_var < resolved.AI_BLUR_LAPLACIAN_THRESHOLD,
        "is_too_dark": mean_brightness < resolved.AI_DARK_MEAN_THRESHOLD,
        "is_too_bright": mean_brightness > resolved.AI_BRIGHT_MEAN_THRESHOLD,
        "laplacian_variance": round(laplacian_var, 2),
        "mean_brightness": round(mean_brightness, 2),
    }
