"""Abstract storage backend interface for uploaded hazard media."""

from abc import ABC, abstractmethod
from typing import BinaryIO


class StorageBackend(ABC):
    """Interface for storing, reading, checking, and deleting binary objects by storage key."""

    @abstractmethod
    def save(self, key: str, data: bytes) -> str:
        """Persist raw bytes under key and return the canonical storage key."""

    @abstractmethod
    def open(self, key: str) -> BinaryIO:
        """Open a stored object for binary reading."""

    @abstractmethod
    def delete(self, key: str) -> bool:
        """Delete an object if present, returning True if removed and False if absent."""

    @abstractmethod
    def exists(self, key: str) -> bool:
        """Return True if an object exists at key."""
