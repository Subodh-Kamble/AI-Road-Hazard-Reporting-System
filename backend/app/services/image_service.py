"""Secure image validation, EXIF orientation/stripping, re-encoding, and cleanup service."""

import hashlib
import logging
import uuid
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO
from typing import BinaryIO

from fastapi import UploadFile
from PIL import Image, ImageOps, UnidentifiedImageError

from app.ai.similarity import compute_phash
from app.core.config import Settings, get_settings
from app.core.exceptions import (
    FileTooLargeError,
    ImageTooSmallError,
    InvalidImageError,
    UnsupportedMediaTypeError,
)
from app.storage.base import StorageBackend
from app.storage.local import get_local_storage

logger = logging.getLogger("app.image")

CHUNK_SIZE = 64 * 1024
MIN_IMAGE_DIMENSION = 320

_FORMAT_SPEC: dict[str, tuple[str, str]] = {
    "JPEG": ("jpg", "image/jpeg"),
    "PNG": ("png", "image/png"),
    "WEBP": ("webp", "image/webp"),
}


@dataclass(frozen=True, slots=True)
class StoredImageMetadata:
    """Metadata produced after validating, sanitizing, re-encoding, and saving an image."""

    storage_key: str
    mime_type: str
    size_bytes: int
    width: int
    height: int
    sha256: str
    phash: str | None = None


def _looks_like_supported_magic(header: bytes) -> bool:
    """Return True if leading bytes match JPEG, PNG, or WebP container headers."""
    if header.startswith(b"\xff\xd8\xff"):
        return True
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    return len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP"


def _read_stream_with_limit(stream: BinaryIO, max_bytes: int) -> bytes:
    """Read a binary stream in chunks and abort immediately if max_bytes is exceeded."""
    buffer = bytearray()
    while True:
        chunk = stream.read(CHUNK_SIZE)
        if not chunk:
            break
        buffer.extend(chunk)
        if len(buffer) > max_bytes:
            raise FileTooLargeError(
                f"Image exceeds maximum allowed size of {max_bytes // (1024 * 1024)} MB."
            )
    if not buffer:
        raise InvalidImageError("Uploaded file is empty.")
    return bytes(buffer)


def _decode_and_sanitize(
    raw_bytes: bytes,
    *,
    max_pixels: int,
) -> tuple[bytes, str, str, int, int]:
    """Decode bytes, enforce image constraints, apply EXIF orientation, strip metadata."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            with Image.open(BytesIO(raw_bytes)) as opened:
                fmt = (opened.format or "").upper()
                if fmt not in _FORMAT_SPEC:
                    raise UnsupportedMediaTypeError(
                        f"Unsupported image format '{fmt or 'unknown'}'. "
                        "Only JPEG, PNG, and WebP are accepted."
                    )

                if getattr(opened, "is_animated", False) or getattr(opened, "n_frames", 1) > 1:
                    raise InvalidImageError("Animated images are not supported.")

                orig_w, orig_h = opened.size
                if orig_w <= 0 or orig_h <= 0 or (orig_w * orig_h) > max_pixels:
                    raise InvalidImageError(
                        f"Image pixel count exceeds maximum allowed {max_pixels} pixels."
                    )

                opened.load()
                transposed = ImageOps.exif_transpose(opened)
        except UnidentifiedImageError:
            if _looks_like_supported_magic(raw_bytes[:16]):
                raise InvalidImageError("Corrupt or unreadable image file.") from None
            raise UnsupportedMediaTypeError(
                "Unsupported file type. Only JPEG, PNG, and WebP images are accepted."
            ) from None
        except (
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
            SyntaxError,
            EOFError,
            OSError,
            ValueError,
        ):
            raise InvalidImageError("Corrupt or invalid image data.") from None

    width, height = transposed.size
    if (width * height) > max_pixels:
        raise InvalidImageError(
            f"Image pixel count exceeds maximum allowed {max_pixels} pixels."
        )
    if width < MIN_IMAGE_DIMENSION or height < MIN_IMAGE_DIMENSION:
        raise ImageTooSmallError(
            f"Image dimensions ({width}x{height}) must be at least "
            f"{MIN_IMAGE_DIMENSION}x{MIN_IMAGE_DIMENSION} pixels."
        )

    if fmt == "JPEG":
        if transposed.mode not in ("RGB", "L"):
            transposed = transposed.convert("RGB")
    elif transposed.mode not in ("RGB", "RGBA", "L", "LA"):
        has_alpha = "transparency" in transposed.info or transposed.mode == "PA"
        transposed = transposed.convert("RGBA" if has_alpha else "RGB")

    # Rebuild pixel buffer from raw bytes so all EXIF, GPS, XMP, ICC, and text chunks are stripped.
    clean_img = Image.frombytes(transposed.mode, transposed.size, transposed.tobytes())

    output = BytesIO()
    if fmt == "JPEG":
        clean_img.save(output, format="JPEG", quality=90, optimize=True)
    elif fmt == "PNG":
        clean_img.save(output, format="PNG", optimize=True)
    else:
        clean_img.save(output, format="WEBP", quality=90, method=4)

    ext, mime_type = _FORMAT_SPEC[fmt]
    return output.getvalue(), ext, mime_type, width, height


def process_and_store_image_stream(
    stream: BinaryIO,
    *,
    storage: StorageBackend | None = None,
    settings: Settings | None = None,
) -> StoredImageMetadata:
    """Validate, sanitize, re-encode, and store an image read in chunks from stream."""
    resolved = settings or get_settings()
    resolved_storage = storage or get_local_storage(resolved)
    max_bytes = resolved.MAX_IMAGE_MB * 1024 * 1024

    raw_bytes = _read_stream_with_limit(stream, max_bytes=max_bytes)
    clean_bytes, ext, mime_type, width, height = _decode_and_sanitize(
        raw_bytes,
        max_pixels=resolved.MAX_IMAGE_PIXELS,
    )

    now = datetime.now(UTC)
    storage_key = f"{now:%Y/%m}/{uuid.uuid4()}.{ext}"
    sha256 = hashlib.sha256(clean_bytes).hexdigest()
    phash = compute_phash(clean_bytes)

    resolved_storage.save(storage_key, clean_bytes)
    return StoredImageMetadata(
        storage_key=storage_key,
        mime_type=mime_type,
        size_bytes=len(clean_bytes),
        width=width,
        height=height,
        sha256=sha256,
        phash=phash,
    )


def save_uploaded_image(
    upload_file: UploadFile,
    *,
    storage: StorageBackend | None = None,
    settings: Settings | None = None,
) -> StoredImageMetadata:
    """Validate and store a FastAPI UploadFile using server-generated keys."""
    return process_and_store_image_stream(
        upload_file.file,
        storage=storage,
        settings=settings,
    )


def cleanup_stored_image(storage: StorageBackend, storage_key: str | None) -> None:
    """Delete a stored image during rollback/cleanup without masking the primary error."""
    if not storage_key:
        return
    try:
        storage.delete(storage_key)
    except Exception as exc:
        logger.warning(
            "Failed to clean up stored image error_type=%s",
            type(exc).__name__,
        )


@contextmanager
def managed_image_upload(
    upload_file: UploadFile,
    *,
    storage: StorageBackend | None = None,
    settings: Settings | None = None,
) -> Iterator[StoredImageMetadata]:
    """Store an uploaded image and automatically delete it if the caller's transaction fails."""
    resolved = settings or get_settings()
    resolved_storage = storage or get_local_storage(resolved)
    metadata = save_uploaded_image(
        upload_file,
        storage=resolved_storage,
        settings=resolved,
    )
    try:
        yield metadata
    except Exception:
        cleanup_stored_image(resolved_storage, metadata.storage_key)
        raise
