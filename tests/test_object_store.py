import hashlib

import pytest

from quantara.object_store import (
    FilesystemObjectStore,
    ObjectConflictError,
    ObjectIntegrityError,
)


def test_filesystem_store_writes_immutable_checksum_verified_objects(tmp_path) -> None:
    store = FilesystemObjectStore(tmp_path)
    content = b"market data payload"

    reference = store.put("raw/provider/2026-10-01.bin", content)
    repeated_reference = store.put("raw/provider/2026-10-01.bin", content)

    assert reference == repeated_reference
    assert reference.checksum == hashlib.sha256(content).hexdigest()
    assert reference.byte_size == len(content)
    assert store.get_verified(reference) == content


def test_filesystem_store_rejects_conflicting_overwrite(tmp_path) -> None:
    store = FilesystemObjectStore(tmp_path)
    store.put("dataset/chunk.parquet", b"first")

    with pytest.raises(ObjectConflictError):
        store.put("dataset/chunk.parquet", b"different")


@pytest.mark.parametrize("key", [".", "../outside", "/absolute/path", "a/../b", "a\\b"])
def test_filesystem_store_rejects_unsafe_keys(tmp_path, key: str) -> None:
    with pytest.raises(ValueError):
        FilesystemObjectStore(tmp_path).put(key, b"data")


def test_filesystem_store_detects_corrupted_object(tmp_path) -> None:
    store = FilesystemObjectStore(tmp_path)
    reference = store.put("dataset/chunk.parquet", b"valid")
    (tmp_path / "dataset" / "chunk.parquet").write_bytes(b"corrupt")

    with pytest.raises(ObjectIntegrityError):
        store.get_verified(reference)
