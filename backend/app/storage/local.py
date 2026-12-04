"""Local filesystem storage backend with strict path-traversal protection."""

import os
import tempfile
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from app.core.config import Settings, get_settings
from app.core.exceptions import InvalidStorageKeyError, NotFoundError
from app.storage.base import StorageBackend


class StoredFileNotFoundError(NotFoundError, FileNotFoundError):
    """Raised when an expected object is missing from storage."""

    default_message = "Stored file not found."


class LocalStorageBackend(StorageBackend):
    """Store uploaded media safely under a configured root directory outside static mounts."""

    def __init__(self, root_dir: Path | str) -> None:
        self.root_dir = Path(root_dir).resolve()

    def _resolve_safe_path(self, key: str) -> Path:
        """Validate key and resolve an absolute path strictly inside root_dir."""
        if not key or not isinstance(key, str) or key != key.strip():
            raise InvalidStorageKeyError("Storage key must be a non-empty trimmed string.")
        if "\x00" in key or "\\" in key or ":" in key or key.startswith("/"):
            raise InvalidStorageKeyError("Storage key contains forbidden path characters.")

        parts = key.split("/")
        if any(part in ("", ".", "..") for part in parts):
            raise InvalidStorageKeyError("Storage key contains invalid path segments.")

        posix = PurePosixPath(key)
        if posix.is_absolute():
            raise InvalidStorageKeyError("Storage key must be a relative path.")

        target = (self.root_dir / Path(*parts)).resolve()
        if target == self.root_dir or not target.is_relative_to(self.root_dir):
            raise InvalidStorageKeyError("Storage key resolves outside upload root.")
        return target

    def save(self, key: str, data: bytes) -> str:
        """Atomically write bytes to disk under root_dir/key."""
        target = self._resolve_safe_path(key)
        target.parent.mkdir(parents=True, exist_ok=True)

        fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", dir=str(target.parent))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(tmp_path, target)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise
        return key

    def open(self, key: str) -> BinaryIO:
        """Open a stored file in binary read mode."""
        target = self._resolve_safe_path(key)
        if not target.is_file():
            raise StoredFileNotFoundError(f"Stored file not found: {key}")
        return target.open("rb")

    def delete(self, key: str) -> bool:
        """Delete a stored file if present; return True if deleted."""
        target = self._resolve_safe_path(key)
        if target.is_file():
            target.unlink()
            return True
        return False

    def exists(self, key: str) -> bool:
        """Return True if a stored file exists at key."""
        target = self._resolve_safe_path(key)
        return target.is_file()


def get_local_storage(settings: Settings | None = None) -> LocalStorageBackend:
    """Instantiate LocalStorageBackend from application settings."""
    resolved = settings or get_settings()
    return LocalStorageBackend(resolved.upload_dir_path)
