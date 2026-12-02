"""Purged and embargoed partition splitting for walk-forward validation (ADR-13).

Guarantees:
1. No future leakage across train and test sets.
2. Purge window drops bars directly adjacent to train boundary to clear indicator overlap.
3. Embargo window prevents post-test information leakage into subsequent folds.
4. Absolute temporal ordering: train_end <= purge_start <= test_start <= embargo_start.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import TYPE_CHECKING

from quantara.market_data import NormalizedCandle
from quantara.validation.types import FoldPartition

if TYPE_CHECKING:
    pass

__all__ = ["generate_purged_wfo_folds", "slice_candles_by_range"]


def generate_purged_wfo_folds(
    candles: Sequence[NormalizedCandle],
    num_folds: int = 5,
    train_ratio: Decimal = Decimal("0.6"),
    purge_pct: Decimal = Decimal("0.01"),
    embargo_pct: Decimal = Decimal("0.01"),
) -> tuple[FoldPartition, ...]:
    """Generate rolling or expanding purged walk-forward folds from candle sequence.

    Args:
        candles: Chronologically sorted candles.
        num_folds: Number of walk-forward validation folds (>= 2).
        train_ratio: Portion of each fold allocated to in-sample training (e.g. 0.6 = 60%).
        purge_pct: Buffer percentage between train and test to purge overlapping indicator state.
        embargo_pct: Buffer percentage following test set to embargo information leakage.

    Returns:
        Tuple of immutable FoldPartitions with nanosecond timestamps.
    """
    if len(candles) < 20:
        raise ValueError(
            f"Insufficient candles for walk-forward partitioning (need >= 20, got {len(candles)})"
        )
    if num_folds < 2:
        raise ValueError("num_folds must be >= 2")
    if train_ratio <= Decimal("0") or train_ratio >= Decimal("1"):
        raise ValueError("train_ratio must be between 0 and 1 exclusive")

    total_bars = len(candles)
    # Total bars divided into (num_folds + 1) step windows for expanding/rolling WFO
    # In standard rolling/anchored WFO, step_size = (total_bars * (1 - train_ratio)) / num_folds
    step_size = max(1, int(float(Decimal(total_bars) * (Decimal("1") - train_ratio)) / num_folds))
    min_train_bars = max(5, int(float(Decimal(total_bars) * train_ratio)))

    folds: list[FoldPartition] = []

    for fold_idx in range(num_folds):
        # Rolling or expanding window:
        # train_start is 0 for anchored expanding window, or rolls forward
        # Let's use standard walk-forward rolling window:
        train_start_idx = fold_idx * step_size
        train_end_idx = train_start_idx + min_train_bars

        if train_end_idx >= total_bars:
            break

        # Calculate purge buffer (in bars)
        purge_bars = max(1, int(float(Decimal(min_train_bars) * purge_pct)))
        purge_start_idx = train_end_idx
        purge_end_idx = min(total_bars - 1, purge_start_idx + purge_bars)

        # Test window starts after purge
        test_start_idx = purge_end_idx
        test_end_idx = min(total_bars, test_start_idx + step_size)

        if test_end_idx <= test_start_idx:
            break

        # Embargo buffer (in bars)
        embargo_bars = max(0, int(float(Decimal(step_size) * embargo_pct)))
        embargo_start_idx = test_end_idx
        embargo_end_idx = min(total_bars, embargo_start_idx + embargo_bars)

        # Timestamps
        train_start_ns = candles[train_start_idx].bar_start_ns
        train_end_ns = candles[train_end_idx - 1].bar_end_ns

        purge_start_ns = train_end_ns
        purge_end_ns = candles[purge_end_idx].bar_start_ns

        test_start_ns = purge_end_ns
        test_end_ns = candles[test_end_idx - 1].bar_end_ns

        embargo_start_ns = test_end_ns
        if embargo_end_idx > embargo_start_idx and embargo_end_idx <= total_bars:
            embargo_end_ns = candles[embargo_end_idx - 1].bar_end_ns
        else:
            embargo_end_ns = embargo_start_ns

        fold = FoldPartition(
            fold_index=fold_idx,
            train_start_ns=train_start_ns,
            train_end_ns=train_end_ns,
            purge_start_ns=purge_start_ns,
            purge_end_ns=purge_end_ns,
            test_start_ns=test_start_ns,
            test_end_ns=test_end_ns,
            embargo_start_ns=embargo_start_ns,
            embargo_end_ns=embargo_end_ns,
        )
        folds.append(fold)

    if not folds:
        raise ValueError("Could not construct any valid walk-forward folds from given candles")

    return tuple(folds)


def slice_candles_by_range(
    candles: Sequence[NormalizedCandle],
    start_ns: int,
    end_ns: int,
) -> tuple[NormalizedCandle, ...]:
    """Slice candle sequence strictly within [start_ns, end_ns] by bar_start_ns and bar_end_ns."""
    return tuple(c for c in candles if c.bar_start_ns >= start_ns and c.bar_end_ns <= end_ns)
