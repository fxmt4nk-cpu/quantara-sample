"""Durable raw-page evidence archive required for deterministic resume."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from quantara.ingestion.protocols import HistoricalPage
from quantara.market_data import InstrumentMapping, RawPage
from quantara.object_store import ObjectIntegrityError, ObjectReference, ObjectStore


@dataclass(frozen=True)
class ArchivedPage:
    raw_page: RawPage
    object_reference: ObjectReference
    metadata_key: str


class RawPageArchive:
    """Archive authorized raw pages in immutable, content-addressed objects."""

    def __init__(self, object_store: ObjectStore) -> None:
        self.object_store = object_store

    @staticmethod
    def _metadata_datetime(value: object) -> datetime:
        if not isinstance(value, str):
            raise ValueError("metadata timestamp must be a string")
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("metadata timestamp must be timezone-aware")
        return parsed.astimezone(UTC)

    @staticmethod
    def object_key(
        source_id: UUID, run_id: UUID, request_key: str, page_number: int, checksum: str
    ) -> str:
        if re.fullmatch(r"[0-9a-f]{64}", request_key) is None:
            raise ValueError("request_key must be a lowercase SHA-256 digest")
        if page_number < 0:
            raise ValueError("page_number must be non-negative")
        if re.fullmatch(r"[0-9a-f]{64}", checksum) is None:
            raise ValueError("checksum must be a lowercase SHA-256 digest")
        return (
            f"raw/source={source_id}/run={run_id}/request={request_key}/"
            f"page={page_number}-{checksum}.bin"
        )

    def put(
        self,
        source_id: UUID,
        run_id: UUID,
        request_key: str,
        page: HistoricalPage,
        mapping: InstrumentMapping,
    ) -> ArchivedPage:
        raw_page = page.raw_page
        if raw_page.source_id != source_id or raw_page.request_key != request_key:
            raise ValueError("raw page source and request identity do not match the request")
        if mapping.source_id != source_id:
            raise ValueError("instrument mapping source does not match the raw page")
        if raw_page.payload_sha256 != hashlib.sha256(raw_page.payload).hexdigest():
            raise ValueError("raw page checksum does not match its payload")

        key = self.object_key(
            source_id,
            run_id,
            request_key,
            raw_page.page_number,
            raw_page.payload_sha256,
        )
        reference = self.object_store.put(key, raw_page.payload)
        content = self.object_store.get(reference.key)
        if (
            reference.checksum != raw_page.payload_sha256
            or hashlib.sha256(content).hexdigest() != raw_page.payload_sha256
            or len(content) != reference.byte_size
        ):
            raise ObjectIntegrityError(f"Raw page integrity verification failed: {key}")

        metadata = {
            "source_id": str(source_id),
            "instrument_id": str(mapping.instrument_id),
            "mapping_id": str(mapping.mapping_id),
            "request_key": request_key,
            "page_number": raw_page.page_number,
            "page_sha256": raw_page.payload_sha256,
            "object_uri": reference.uri,
            "received_at": raw_page.received_at.isoformat(),
            "provider_timestamp": (
                raw_page.provider_timestamp.isoformat()
                if raw_page.provider_timestamp is not None
                else None
            ),
            "cursor_in": raw_page.cursor_in,
            "cursor_out": raw_page.cursor_out,
            "coverage_start": page.coverage_start.isoformat(),
            "coverage_end": page.coverage_end.isoformat(),
        }
        metadata_body = json.dumps(
            metadata, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        metadata_checksum = hashlib.sha256(metadata_body).hexdigest()
        metadata_object = {**metadata, "metadata_sha256": metadata_checksum}
        metadata_bytes = json.dumps(
            metadata_object, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        metadata_key = key.removesuffix(".bin") + ".meta.json"
        metadata_reference = self.object_store.put(metadata_key, metadata_bytes)
        metadata_readback = self.object_store.get(metadata_reference.key)
        if (
            hashlib.sha256(metadata_readback).hexdigest() != metadata_reference.checksum
            or len(metadata_readback) != metadata_reference.byte_size
        ):
            raise ObjectIntegrityError(f"Raw page metadata verification failed: {metadata_key}")

        return ArchivedPage(
            raw_page=RawPage(
                source_id=raw_page.source_id,
                request_key=raw_page.request_key,
                page_number=raw_page.page_number,
                received_at=raw_page.received_at,
                payload=raw_page.payload,
                payload_sha256=raw_page.payload_sha256,
                provider_timestamp=raw_page.provider_timestamp,
                cursor_in=raw_page.cursor_in,
                cursor_out=raw_page.cursor_out,
                object_uri=reference.uri,
                retention_policy="explicitly-authorized",
            ),
            object_reference=reference,
            metadata_key=metadata_key,
        )

    def get(
        self,
        source_id: UUID,
        run_id: UUID,
        request_key: str,
        page_number: int,
        checksum: str,
        *,
        expected_cursor_in: str | None,
        expected_cursor_out: str | None,
        mapping: InstrumentMapping,
    ) -> HistoricalPage:
        key = self.object_key(source_id, run_id, request_key, page_number, checksum)
        payload = self.object_store.get(key)
        if hashlib.sha256(payload).hexdigest() != checksum:
            raise ObjectIntegrityError(f"Raw page integrity verification failed: {key}")
        metadata_key = key.removesuffix(".bin") + ".meta.json"
        metadata_bytes = self.object_store.get(metadata_key)
        try:
            metadata = json.loads(metadata_bytes)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ObjectIntegrityError(f"Raw page metadata is invalid: {metadata_key}") from error
        if not isinstance(metadata, dict):
            raise ObjectIntegrityError(f"Raw page metadata is invalid: {metadata_key}")
        metadata_checksum = metadata.pop("metadata_sha256", None)
        canonical_metadata = json.dumps(
            metadata, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        if (
            metadata_checksum != hashlib.sha256(canonical_metadata).hexdigest()
            or metadata.get("source_id") != str(source_id)
            or metadata.get("request_key") != request_key
            or metadata.get("page_number") != page_number
            or metadata.get("page_sha256") != checksum
            or metadata.get("instrument_id") != str(mapping.instrument_id)
            or metadata.get("mapping_id") != str(mapping.mapping_id)
            or not isinstance(metadata.get("object_uri"), str)
            or metadata.get("cursor_in") != expected_cursor_in
            or metadata.get("cursor_out") != expected_cursor_out
        ):
            raise ObjectIntegrityError(
                f"Raw page metadata does not match checkpoint: {metadata_key}"
            )
        try:
            received_at = self._metadata_datetime(metadata["received_at"])
            provider_timestamp = (
                self._metadata_datetime(metadata["provider_timestamp"])
                if metadata["provider_timestamp"]
                else None
            )
            coverage_start = self._metadata_datetime(metadata["coverage_start"])
            coverage_end = self._metadata_datetime(metadata["coverage_end"])
            raw_page = RawPage(
                source_id=source_id,
                request_key=request_key,
                page_number=page_number,
                received_at=received_at,
                payload=payload,
                payload_sha256=checksum,
                provider_timestamp=provider_timestamp,
                cursor_in=expected_cursor_in,
                cursor_out=expected_cursor_out,
                object_uri=metadata["object_uri"],
                retention_policy="explicitly-authorized",
            )
        except (KeyError, TypeError, ValueError) as error:
            raise ObjectIntegrityError(
                f"Raw page metadata is incomplete: {metadata_key}"
            ) from error
        return HistoricalPage(
            raw_page=raw_page,
            coverage_start=coverage_start,
            coverage_end=coverage_end,
        )
