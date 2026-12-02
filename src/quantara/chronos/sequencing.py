"""CHRONOS sequencing and duplicate detection engine."""

from __future__ import annotations

import collections
from dataclasses import dataclass

from quantara.chronos.types import DataQualityStatus, StreamMessage

__all__ = ["SequenceGuard", "SequenceVerificationResult"]


@dataclass(frozen=True)
class SequenceVerificationResult:
    """Outcome of sequence check on incoming stream message."""

    is_valid: bool
    is_duplicate: bool
    is_gap: bool
    expected_sequence: int
    observed_sequence: int
    gap_size: int
    quality_status: DataQualityStatus


class SequenceGuard:
    """Tracks sequence numbers per source/channel and detects duplicates and gaps."""

    def __init__(self, *, max_cache_size: int = 10_000) -> None:
        self._last_sequences: dict[str, int] = {}
        self._seen_sequences: dict[str, set[int]] = {}
        self._recent_queue: dict[str, collections.deque[int]] = {}
        self._max_cache_size = max_cache_size

    def check_and_update(self, message: StreamMessage) -> SequenceVerificationResult:
        """Verify message sequence, update internal state, and return quality outcome."""
        key = f"{message.source}:{message.channel}"
        seq = message.sequence

        if key not in self._seen_sequences:
            self._seen_sequences[key] = set()
            self._recent_queue[key] = collections.deque()
            self._last_sequences[key] = seq
            self._seen_sequences[key].add(seq)
            self._recent_queue[key].append(seq)
            return SequenceVerificationResult(
                is_valid=True,
                is_duplicate=False,
                is_gap=False,
                expected_sequence=seq,
                observed_sequence=seq,
                gap_size=0,
                quality_status=DataQualityStatus.PRISTINE,
            )

        seen_set = self._seen_sequences[key]
        last_seq = self._last_sequences[key]

        # Duplicate detection
        if seq in seen_set:
            return SequenceVerificationResult(
                is_valid=False,
                is_duplicate=True,
                is_gap=False,
                expected_sequence=last_seq + 1,
                observed_sequence=seq,
                gap_size=0,
                quality_status=DataQualityStatus.DEGRADED,
            )

        # Sequence gap or out-of-order check
        expected = last_seq + 1
        if seq > expected:
            gap = seq - expected
            self._record_seq(key, seq)
            self._last_sequences[key] = seq
            return SequenceVerificationResult(
                is_valid=True,
                is_duplicate=False,
                is_gap=True,
                expected_sequence=expected,
                observed_sequence=seq,
                gap_size=gap,
                quality_status=DataQualityStatus.GAP_DETECTED,
            )
        elif seq < expected:
            # Out of order delivery
            self._record_seq(key, seq)
            return SequenceVerificationResult(
                is_valid=False,
                is_duplicate=False,
                is_gap=False,
                expected_sequence=expected,
                observed_sequence=seq,
                gap_size=0,
                quality_status=DataQualityStatus.UNSYNCHRONIZED,
            )

        # Pristine monotonic advance
        self._record_seq(key, seq)
        self._last_sequences[key] = seq
        return SequenceVerificationResult(
            is_valid=True,
            is_duplicate=False,
            is_gap=False,
            expected_sequence=expected,
            observed_sequence=seq,
            gap_size=0,
            quality_status=DataQualityStatus.PRISTINE,
        )

    def _record_seq(self, key: str, seq: int) -> None:
        seen = self._seen_sequences[key]
        queue = self._recent_queue[key]
        seen.add(seq)
        queue.append(seq)
        if len(queue) > self._max_cache_size:
            evicted = queue.popleft()
            seen.discard(evicted)

    def reset(self, key: str | None = None) -> None:
        """Reset tracking state after reconnect or transport reset."""
        if key is not None:
            self._seen_sequences.pop(key, None)
            self._recent_queue.pop(key, None)
            self._last_sequences.pop(key, None)
        else:
            self._seen_sequences.clear()
            self._recent_queue.clear()
            self._last_sequences.clear()
