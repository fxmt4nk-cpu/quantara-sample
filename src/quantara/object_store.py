"""Vendor-neutral object storage contract and filesystem development adapter."""

from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Protocol


class ObjectConflictError(RuntimeError):
    """Raised when an immutable object key already contains different bytes."""


class ObjectIntegrityError(RuntimeError):
    """Raised when an object does not match its recorded checksum."""


@dataclass(frozen=True)
class ObjectReference:
    key: str
    uri: str
    checksum: str
    byte_size: int


class ObjectStore(Protocol):
    def put(self, key: str, content: bytes) -> ObjectReference: ...

    def get(self, key: str) -> bytes: ...


class FilesystemObjectStore:
    """Store immutable objects under a local root using atomic publication."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().resolve()

    def _path_for(self, key: str) -> Path:
        if not key or "\\" in key or "\x00" in key:
            raise ValueError("Object keys must be non-empty POSIX relative paths")
        relative_path = PurePosixPath(key)
        if (
            not relative_path.parts
            or relative_path.is_absolute()
            or any(part in {"", ".", ".."} for part in relative_path.parts)
        ):
            raise ValueError("Object keys must not escape the storage root")

        path = self.root.joinpath(*relative_path.parts)
        if not path.resolve(strict=False).is_relative_to(self.root):
            raise ValueError("Object keys must not escape the storage root")
        return path

    @staticmethod
    def _checksum(content: bytes) -> str:
        return hashlib.sha256(content).hexdigest()

    def put(self, key: str, content: bytes) -> ObjectReference:
        """Publish bytes once; repeated identical writes are safe and deterministic."""
        target = self._path_for(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        checksum = self._checksum(content)
        temporary_path: Path | None = None

        try:
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temporary:
                temporary_path = Path(temporary.name)
                temporary.write(content)
                temporary.flush()
                os.fsync(temporary.fileno())

            try:
                os.link(temporary_path, target)
            except FileExistsError as error:
                existing_checksum = self._checksum(target.read_bytes())
                if existing_checksum != checksum:
                    raise ObjectConflictError(
                        f"Object key already contains different data: {key}"
                    ) from error
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

        return ObjectReference(
            key=key,
            uri=target.as_uri(),
            checksum=checksum,
            byte_size=len(content),
        )

    def get(self, key: str) -> bytes:
        return self._path_for(key).read_bytes()

    def get_verified(self, reference: ObjectReference) -> bytes:
        """Read an object and verify it against its manifest reference."""
        content = self.get(reference.key)
        actual_checksum = self._checksum(content)
        if actual_checksum != reference.checksum or len(content) != reference.byte_size:
            raise ObjectIntegrityError(f"Object integrity verification failed: {reference.key}")
        return content
