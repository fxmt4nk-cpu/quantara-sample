"""Research run records, cost accounting, licensing refs, replay tolerance (R7, R8, R10, R11).

Pure payload builders and diffs - no database, no I/O. Persistence (table
``experiment_metrics`` etc.) lands only after the Phase 4 table ADRs.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal

__all__ = ["CostRecord", "Metric", "MetricDiff", "RunRecord", "replay_check"]

_MAX_INTEGER_DIGITS = 20
_MAX_FRACTIONAL_DIGITS = 18
_MAX_ABS_VALUE = Decimal("1e20")


def _validate_decimal(value: object, field_name: str) -> Decimal:
    """Validate and normalize a Decimal value representable in NUMERIC(38,18)."""
    if isinstance(value, (bool, float)):
        raise ValueError(f"{field_name} must be a Decimal or int (float/bool rejected)")
    if isinstance(value, int):
        decimal_value = Decimal(value)
    elif isinstance(value, Decimal):
        decimal_value = value
    else:
        raise ValueError(f"{field_name} must be a Decimal or int")

    if not decimal_value.is_finite():
        raise ValueError(f"{field_name} must be finite (no NaN/Inf)")

    if abs(decimal_value) >= _MAX_ABS_VALUE:
        raise ValueError(
            f"{field_name} exceeds NUMERIC(38,18) max integer digits (20): {decimal_value}"
        )

    exp = decimal_value.as_tuple().exponent
    if not isinstance(exp, int) or exp < -_MAX_FRACTIONAL_DIGITS:
        raise ValueError(
            f"{field_name} exceeds NUMERIC(38,18) max fractional digits (18): {decimal_value}"
        )

    return decimal_value


@dataclass(frozen=True, slots=True)
class CostRecord:
    """Per-run resource accounting recorded before any paid tier (R8)."""

    rows_read: int
    api_calls: int
    compute_seconds: float
    slippage_bps: Decimal
    brokerage: Decimal

    def __post_init__(self) -> None:
        for name in ("rows_read", "api_calls"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"costs.{name} must be an int")
            if value < 0:
                raise ValueError(f"costs.{name} must be >= 0")

        if isinstance(self.compute_seconds, bool) or not isinstance(
            self.compute_seconds, (int, float)
        ):
            raise ValueError("costs.compute_seconds must be a number")
        if not math.isfinite(self.compute_seconds):
            raise ValueError("costs.compute_seconds must be finite (no NaN/Inf)")
        if self.compute_seconds < 0:
            raise ValueError("costs.compute_seconds must be >= 0")
        object.__setattr__(self, "compute_seconds", float(self.compute_seconds))

        slippage = _validate_decimal(self.slippage_bps, "costs.slippage_bps")
        if slippage < 0:
            raise ValueError("costs.slippage_bps must be >= 0")
        object.__setattr__(self, "slippage_bps", slippage)

        brokerage = _validate_decimal(self.brokerage, "costs.brokerage")
        if brokerage < 0:
            raise ValueError("costs.brokerage must be >= 0")
        object.__setattr__(self, "brokerage", brokerage)


@dataclass(frozen=True, slots=True)
class Metric:
    """A normalized experiment metric with its replay tolerance (R7)."""

    value: Decimal
    tolerance: Decimal

    def __post_init__(self) -> None:
        val = _validate_decimal(self.value, "metric value")
        tol = _validate_decimal(self.tolerance, "metric tolerance")
        if tol < 0:
            raise ValueError("tolerance must be >= 0")
        object.__setattr__(self, "value", val)
        object.__setattr__(self, "tolerance", tol)


@dataclass(frozen=True, slots=True)
class MetricDiff:
    """One replay comparison row (R11)."""

    name: str
    expected: Decimal | None
    actual: Decimal | None
    tolerance: Decimal | None
    ok: bool
    reason: str = ""


@dataclass(frozen=True, slots=True)
class RunRecord:
    """Everything a reproducible research run carries (R7, R8, R10)."""

    fingerprint: str
    license_refs: tuple[str, ...]
    data_version_ids: tuple[str, ...]
    costs: CostRecord
    metrics: Mapping[str, Metric] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if isinstance(self.fingerprint, str) and not self.fingerprint.strip():
            raise ValueError("fingerprint cannot be empty")
        if not self.fingerprint:
            raise ValueError("fingerprint is required")
        if not self.license_refs:
            raise ValueError("license_refs cannot be empty (R10)")
        if any(not ref or not ref.strip() for ref in self.license_refs):
            raise ValueError("license_refs entries cannot be blank")
        if not self.data_version_ids:
            raise ValueError("data_version_ids cannot be empty (R10)")
        if any(not ref or not ref.strip() for ref in self.data_version_ids):
            raise ValueError("data_version_ids entries cannot be blank")


def replay_check(
    record: RunRecord, rerun_metrics: Mapping[str, Decimal | int]
) -> tuple[MetricDiff, ...]:
    """Diff a rerun's metrics against the recorded run, per-metric tolerance (R11)."""
    diffs: list[MetricDiff] = []
    for name, metric in record.metrics.items():
        if name not in rerun_metrics:
            diffs.append(MetricDiff(name, metric.value, None, metric.tolerance, False, "missing"))
            continue
        actual_raw = rerun_metrics[name]
        actual = _validate_decimal(actual_raw, f"rerun metric {name!r}")
        ok = abs(actual - metric.value) <= metric.tolerance
        diffs.append(
            MetricDiff(
                name,
                metric.value,
                actual,
                metric.tolerance,
                ok,
                "" if ok else "outside tolerance",
            )
        )
    for name in sorted(set(rerun_metrics) - set(record.metrics)):
        actual_raw = rerun_metrics[name]
        actual = _validate_decimal(actual_raw, f"rerun metric {name!r}")
        diffs.append(MetricDiff(name, None, actual, None, False, "unexpected metric"))
    return tuple(diffs)
