"""Tests for image validation, chunked size limits, EXIF sanitization, and cleanup."""

import hashlib
import re
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import UploadFile
from PIL import Image
from PIL.TiffImagePlugin import IFDRational
from starlette.datastructures import Headers

from app.core.config import Settings
from app.core.exceptions import (
    FileTooLargeError,
    ImageTooSmallError,
    InvalidImageError,
    UnsupportedMediaTypeError,
)
from app.main import create_app
from app.services.image_service import (
    cleanup_stored_image,
    managed_image_upload,
    process_and_store_image_stream,
    save_uploaded_image,
)
from app.storage.local import LocalStorageBackend


def _make_settings(tmp_path: Path, *, max_mb: int = 8, max_pixels: int = 40_000_000) -> Settings:
    return Settings(
        APP_ENV="test",
        DATABASE_URL="postgresql+psycopg://u:p@127.0.0.1:5432/roadhazard_test",
        SECRET_KEY="test-only-secret-key-with-at-least-32-chars",
        UPLOAD_DIR=str(tmp_path),
        MAX_IMAGE_MB=max_mb,
        MAX_IMAGE_PIXELS=max_pixels,
        _env_file=None,
    )


def _encode_image(
    fmt: str,
    size: tuple[int, int] = (400, 360),
    color: tuple[int, int, int] = (40, 120, 200),
    exif_bytes: bytes | None = None,
) -> bytes:
    img = Image.new("RGB", size, color)
    buf = BytesIO()
    if exif_bytes is not None:
        img.save(buf, format=fmt, exif=exif_bytes)
    else:
        img.save(buf, format=fmt)
    return buf.getvalue()


def _make_upload(
    raw: bytes,
    *,
    filename: str = "photo.jpg",
    content_type: str = "image/jpeg",
) -> UploadFile:
    return UploadFile(
        file=BytesIO(raw),
        filename=filename,
        headers=Headers({"content-type": content_type}),
    )


@pytest.mark.parametrize(
    ("fmt", "expected_ext", "expected_mime"),
    [
        ("JPEG", "jpg", "image/jpeg"),
        ("PNG", "png", "image/png"),
        ("WEBP", "webp", "image/webp"),
    ],
)
def test_accepts_each_valid_format_and_ignores_client_filename(
    tmp_path: Path,
    fmt: str,
    expected_ext: str,
    expected_mime: str,
) -> None:
    settings = _make_settings(tmp_path)
    storage = LocalStorageBackend(tmp_path)
    raw = _encode_image(fmt, size=(420, 340))
    # Spoofed extension & content-type should be ignored; content determines format.
    upload = _make_upload(
        raw,
        filename="../../evil_name.txt",
        content_type="text/plain",
    )

    result = save_uploaded_image(upload, storage=storage, settings=settings)

    assert re.fullmatch(
        rf"\d{{4}}/\d{{2}}/[0-9a-f-]{{36}}\.{expected_ext}",
        result.storage_key,
    )
    assert result.mime_type == expected_mime
    assert result.width == 420
    assert result.height == 340
    assert result.size_bytes > 0
    assert storage.exists(result.storage_key)

    with storage.open(result.storage_key) as handle:
        stored_bytes = handle.read()
    assert len(stored_bytes) == result.size_bytes
    assert hashlib.sha256(stored_bytes).hexdigest() == result.sha256


def test_rejects_renamed_text_file_and_unsupported_image_format(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    storage = LocalStorageBackend(tmp_path)

    text_upload = _make_upload(
        b"This is plain text disguised as a JPEG.",
        filename="hazard.jpg",
        content_type="image/jpeg",
    )
    with pytest.raises(UnsupportedMediaTypeError) as exc_info:
        save_uploaded_image(text_upload, storage=storage, settings=settings)
    assert exc_info.value.status_code == 415
    assert exc_info.value.default_code == "UNSUPPORTED_TYPE"

    gif_bytes = _encode_image("GIF", size=(400, 400))
    gif_upload = _make_upload(gif_bytes, filename="hazard.jpg", content_type="image/jpeg")
    with pytest.raises(UnsupportedMediaTypeError) as gif_exc:
        save_uploaded_image(gif_upload, storage=storage, settings=settings)
    assert gif_exc.value.status_code == 415


def test_rejects_empty_corrupt_and_animated_images(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    storage = LocalStorageBackend(tmp_path)

    # Empty
    with pytest.raises(InvalidImageError) as empty_exc:
        save_uploaded_image(_make_upload(b""), storage=storage, settings=settings)
    assert empty_exc.value.status_code == 422
    assert empty_exc.value.default_code == "INVALID_IMAGE"

    # Corrupt JPEG bytes
    corrupt_jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01corrupt_payload"
    with pytest.raises(InvalidImageError):
        save_uploaded_image(_make_upload(corrupt_jpeg), storage=storage, settings=settings)

    # Animated WebP
    frame1 = Image.new("RGB", (360, 360), (255, 0, 0))
    frame2 = Image.new("RGB", (360, 360), (0, 255, 0))
    anim_buf = BytesIO()
    frame1.save(anim_buf, format="WEBP", save_all=True, append_images=[frame2], duration=100)
    with pytest.raises(InvalidImageError):
        save_uploaded_image(
            _make_upload(anim_buf.getvalue(), filename="anim.webp", content_type="image/webp"),
            storage=storage,
            settings=settings,
        )


def test_enforces_size_limit_while_reading_chunks(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, max_mb=1)
    storage = LocalStorageBackend(tmp_path)

    class _ChunkedStream:
        def __init__(self) -> None:
            self.calls = 0

        def read(self, size: int = -1) -> bytes:
            self.calls += 1
            if self.calls > 25:
                raise AssertionError("Stream should abort early instead of buffering everything")
            return b"\xff\xd8\xff" + b"a" * (max(size, 65536) - 3)

    stream = _ChunkedStream()
    with pytest.raises(FileTooLargeError) as exc_info:
        process_and_store_image_stream(stream, storage=storage, settings=settings)  # type: ignore[arg-type]
    assert exc_info.value.status_code == 413
    assert exc_info.value.default_code == "FILE_TOO_LARGE"
    assert stream.calls <= 20


def test_rejects_too_many_pixels_and_too_small_images(tmp_path: Path) -> None:
    # Too many pixels (400x400 = 160,000 > 100,000)
    pixel_limited = _make_settings(tmp_path, max_pixels=100_000)
    storage = LocalStorageBackend(tmp_path)
    with pytest.raises(InvalidImageError) as px_exc:
        save_uploaded_image(
            _make_upload(_encode_image("PNG", size=(400, 400))),
            storage=storage,
            settings=pixel_limited,
        )
    assert px_exc.value.status_code == 422
    assert px_exc.value.default_code == "INVALID_IMAGE"

    # Too small (319x400 < 320x320)
    normal_settings = _make_settings(tmp_path)
    with pytest.raises(ImageTooSmallError) as small_exc:
        save_uploaded_image(
            _make_upload(_encode_image("JPEG", size=(319, 400))),
            storage=storage,
            settings=normal_settings,
        )
    assert small_exc.value.status_code == 422
    assert small_exc.value.default_code == "IMAGE_TOO_SMALL"


def test_removes_exif_gps_and_applies_exif_orientation(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    storage = LocalStorageBackend(tmp_path)

    # Create a 400x320 image with top-left red square and bottom-right blue square.
    img = Image.new("RGB", (400, 320), (255, 255, 255))
    for x in range(40):
        for y in range(40):
            img.putpixel((x, y), (255, 0, 0))
    for x in range(360, 400):
        for y in range(280, 320):
            img.putpixel((x, y), (0, 0, 255))

    # Attach EXIF Make + GPSLatitude + Orientation=6 (90 deg CW -> becomes 320x400)
    exif = Image.Exif()
    exif[271] = "TestCamera"  # Make
    exif[274] = 6  # Orientation: Rotate 90 CW
    exif[34853] = {
        1: "N",
        2: (IFDRational(18, 1), IFDRational(31, 1), IFDRational(13, 1)),
        3: "E",
        4: (IFDRational(73, 1), IFDRational(51, 1), IFDRational(24, 1)),
    }

    buf = BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes(), quality=95)
    raw_with_exif = buf.getvalue()
    with Image.open(BytesIO(raw_with_exif)) as pre_check:
        assert 34853 in pre_check.getexif()

    result = save_uploaded_image(
        _make_upload(raw_with_exif),
        storage=storage,
        settings=settings,
    )

    # After 90 deg CW rotation, 400x320 becomes 320x400
    assert result.width == 320
    assert result.height == 400

    with storage.open(result.storage_key) as handle:
        stored_bytes = handle.read()

    assert b"TestCamera" not in stored_bytes
    with Image.open(BytesIO(stored_bytes)) as reopened:
        assert reopened.size == (320, 400)
        assert len(reopened.getexif()) == 0
        assert "exif" not in reopened.info
        # Original top-left red pixel moved to top-right after 90 deg CW rotation
        top_right_pixel = reopened.getpixel((300, 20))
        assert top_right_pixel[0] > 200 and top_right_pixel[2] < 60


def test_cleanup_removes_orphan_file_on_transaction_failure(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    storage = LocalStorageBackend(tmp_path)
    upload = _make_upload(_encode_image("PNG", size=(360, 360)))

    saved_key: str | None = None
    with (
        pytest.raises(RuntimeError, match="DB insert failed"),
        managed_image_upload(upload, storage=storage, settings=settings) as meta,
    ):
        saved_key = meta.storage_key
        assert storage.exists(saved_key) is True
        raise RuntimeError("DB insert failed")

    assert saved_key is not None
    assert storage.exists(saved_key) is False

    # Direct cleanup helper is also idempotent
    cleanup_stored_image(storage, saved_key)
    cleanup_stored_image(storage, None)


def test_no_static_upload_mount_exposed(app_settings: Settings) -> None:
    app = create_app(settings=app_settings)
    route_paths = {getattr(route, "path", "") for route in app.routes}
    assert all("upload" not in path.lower() for path in route_paths)
