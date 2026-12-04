"""Tests for StorageBackend and LocalStorageBackend path-traversal safety."""

from pathlib import Path

import pytest

from app.core.exceptions import InvalidStorageKeyError
from app.storage.local import LocalStorageBackend, StoredFileNotFoundError


def test_local_storage_save_open_exists_delete(tmp_path: Path) -> None:
    storage = LocalStorageBackend(tmp_path)
    key = "2026/12/test-image.jpg"
    payload = b"binary-image-payload"

    assert storage.exists(key) is False
    saved_key = storage.save(key, payload)
    assert saved_key == key
    assert storage.exists(key) is True

    with storage.open(key) as handle:
        assert handle.read() == payload

    assert storage.delete(key) is True
    assert storage.exists(key) is False
    assert storage.delete(key) is False


def test_local_storage_open_missing_raises(tmp_path: Path) -> None:
    storage = LocalStorageBackend(tmp_path)
    with pytest.raises(StoredFileNotFoundError):
        storage.open("2026/12/missing.jpg")


@pytest.mark.parametrize(
    "bad_key",
    [
        "",
        "   ",
        ".",
        "..",
        "../secret.jpg",
        "2026/../../secret.jpg",
        "/etc/passwd",
        "2026\\12\\photo.jpg",
        "C:photo.jpg",
        "2026/12/bad\x00.jpg",
        "2026//12/photo.jpg",
    ],
)
def test_local_storage_blocks_path_traversal_and_invalid_keys(
    tmp_path: Path,
    bad_key: str,
) -> None:
    storage = LocalStorageBackend(tmp_path)
    for fn in (
        lambda: storage.save(bad_key, b"x"),
        lambda: storage.open(bad_key),
        lambda: storage.delete(bad_key),
        lambda: storage.exists(bad_key),
    ):
        with pytest.raises(InvalidStorageKeyError):
            fn()
