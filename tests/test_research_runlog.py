"""Failing-first tests for research run records + replay tolerance diff (R7, R8, R10, R11)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from quantara.research.runlog import (
    CostRecord,
    Metric,
    MetricDiff,
    RunRecord,
    replay_check,
)


def _costs(**overrides: object) -> CostRecord:
    kwargs: dict[str, object] = {
        "rows_read": 10_000,
        "api_calls": 12,
        "compute_seconds": 3.5,
        "slippage_bps": Decimal("1.5"),
        "brokerage": Decimal("0.0"),
    }
    kwargs.update(overrides)
    return CostRecord(**kwargs)  # type: ignore[arg-type]


def _record() -> RunRecord:
    return RunRecord(
        fingerprint="a" * 64,
        license_refs=("license:cc-by-4.0",),
        data_version_ids=("2026-10-06",),
        costs=_costs(),
        metrics={
            "sharpe": Metric(value=Decimal("1.25"), tolerance=Decimal("0.05")),
            "max_drawdown": Metric(value=Decimal("-0.18"), tolerance=Decimal("0.01")),
        },
    )


def test_valid_record_constructs() -> None:
    record = _record()
    assert record.fingerprint == "a" * 64
    assert record.costs.rows_read == 10_000
    assert record.costs.slippage_bps == Decimal("1.5")
    assert record.costs.brokerage == Decimal("0.0")


def test_empty_license_refs_rejected() -> None:
    with pytest.raises(ValueError, match="license"):
        RunRecord(
            fingerprint="a" * 64,
            license_refs=(),
            data_version_ids=("2026-10-06",),
            costs=_costs(),
            metrics={"sharpe": Metric(value=Decimal("1.0"), tolerance=Decimal("0.01"))},
        )


def test_empty_data_versions_rejected() -> None:
    with pytest.raises(ValueError, match="data_version"):
        RunRecord(
            fingerprint="a" * 64,
            license_refs=("license:cc-by-4.0",),
            data_version_ids=(),
            costs=_costs(),
            metrics={"sharpe": Metric(value=Decimal("1.0"), tolerance=Decimal("0.01"))},
        )


def test_blank_fingerprint_rejected() -> None:
    with pytest.raises(ValueError, match="fingerprint"):
        RunRecord(
            fingerprint="  ",
            license_refs=("license:cc-by-4.0",),
            data_version_ids=("2026-10-06",),
            costs=_costs(),
            metrics={"sharpe": Metric(value=Decimal("1.0"), tolerance=Decimal("0.01"))},
        )


@pytest.mark.parametrize(
    "field", ["rows_read", "api_calls", "compute_seconds", "slippage_bps", "brokerage"]
)
def test_negative_costs_rejected(field: str) -> None:
    with pytest.raises(ValueError, match="costs"):
        _costs(**{field: -1})


def test_negative_metric_tolerance_rejected() -> None:
    with pytest.raises(ValueError, match="tolerance"):
        Metric(value=Decimal("1.0"), tolerance=Decimal("-0.1"))


def test_metric_converts_int_to_decimal() -> None:
    m = Metric(value=1, tolerance=0)
    assert isinstance(m.value, Decimal)
    assert m.value == Decimal("1")
    assert isinstance(m.tolerance, Decimal)
    assert m.tolerance == Decimal("0")


@pytest.mark.parametrize("val", [1.25, 0.05, 1e-3])
def test_metric_rejects_float(val: float) -> None:
    with pytest.raises(ValueError, match="float"):
        Metric(value=val, tolerance=Decimal("0.01"))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="float"):
        Metric(value=Decimal("1.0"), tolerance=val)  # type: ignore[arg-type]


@pytest.mark.parametrize("val", [True, False])
def test_metric_rejects_bool(val: bool) -> None:
    with pytest.raises(ValueError, match="float/bool rejected"):
        Metric(value=val, tolerance=Decimal("0.01"))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="float/bool rejected"):
        Metric(value=Decimal("1.0"), tolerance=val)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_dec",
    [
        Decimal("NaN"),
        Decimal("sNaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
    ],
)
def test_metric_rejects_non_finite_decimal(bad_dec: Decimal) -> None:
    with pytest.raises(ValueError, match="finite"):
        Metric(value=bad_dec, tolerance=Decimal("0.01"))
    with pytest.raises(ValueError, match="finite"):
        Metric(value=Decimal("1.0"), tolerance=bad_dec)


def test_metric_numeric38_18_fractional_boundary() -> None:
    # 18 fractional digits: accepted
    exact_18 = Decimal("0." + "1" * 18)
    m = Metric(value=exact_18, tolerance=exact_18)
    assert m.value == exact_18

    # 19 fractional digits: rejected
    too_many_19 = Decimal("0." + "1" * 19)
    with pytest.raises(ValueError, match="fractional digits"):
        Metric(value=too_many_19, tolerance=Decimal("0.01"))
    with pytest.raises(ValueError, match="fractional digits"):
        Metric(value=Decimal("1.0"), tolerance=too_many_19)


def test_metric_numeric38_18_integer_boundary() -> None:
    # 20 integer digits: accepted (99...99 with 20 nines)
    max_20_int = Decimal("9" * 20)
    m = Metric(value=max_20_int, tolerance=Decimal("0"))
    assert m.value == max_20_int

    # 21 integer digits (1e20): rejected
    too_large_21 = Decimal("1" + "0" * 20)
    with pytest.raises(ValueError, match="integer digits"):
        Metric(value=too_large_21, tolerance=Decimal("0"))
    with pytest.raises(ValueError, match="integer digits"):
        Metric(value=Decimal("0"), tolerance=too_large_21)


def test_cost_record_decimal_financial_fields() -> None:
    # slippage_bps and brokerage accept int or Decimal, reject float/bool
    cost = CostRecord(
        rows_read=100,
        api_calls=5,
        compute_seconds=1.25,
        slippage_bps=2,
        brokerage=0,
    )
    assert cost.slippage_bps == Decimal("2")
    assert cost.brokerage == Decimal("0")

    with pytest.raises(ValueError, match="float/bool rejected"):
        _costs(slippage_bps=1.5)
    with pytest.raises(ValueError, match="float/bool rejected"):
        _costs(brokerage=0.5)
    with pytest.raises(ValueError, match="float/bool rejected"):
        _costs(slippage_bps=True)


def test_cost_record_compute_seconds_float_allowed() -> None:
    cost = _costs(compute_seconds=10.5)
    assert cost.compute_seconds == 10.5
    cost_int = _costs(compute_seconds=10)
    assert cost_int.compute_seconds == 10.0


def test_replay_check_passes_within_tolerance() -> None:
    record = _record()
    diffs = replay_check(
        record,
        {"sharpe": Decimal("1.27"), "max_drawdown": Decimal("-0.175")},
    )

    assert all(d.ok for d in diffs)
    assert {d.name for d in diffs} == {"sharpe", "max_drawdown"}


def test_replay_check_fails_outside_tolerance() -> None:
    record = _record()
    diffs = replay_check(
        record,
        {"sharpe": Decimal("1.60"), "max_drawdown": Decimal("-0.175")},
    )

    by_name = {d.name: d for d in diffs}
    assert by_name["sharpe"].ok is False
    assert by_name["max_drawdown"].ok is True


def test_replay_check_exact_match_zero_tolerance() -> None:
    rec = RunRecord(
        fingerprint="b" * 64,
        license_refs=("license:cc-by-4.0",),
        data_version_ids=("2026-10-06",),
        costs=_costs(),
        metrics={"win_rate": Metric(value=Decimal("0.65"), tolerance=Decimal("0"))},
    )
    # Exact match passes
    diffs = replay_check(rec, {"win_rate": Decimal("0.65")})
    assert diffs[0].ok is True

    # Any deviation fails
    diffs_off = replay_check(rec, {"win_rate": Decimal("0.650000000000000001")})
    assert diffs_off[0].ok is False


def test_replay_check_rejects_float_inputs() -> None:
    record = _record()
    with pytest.raises(ValueError, match="float"):
        replay_check(record, {"sharpe": 1.25})  # type: ignore[arg-type]


def test_replay_check_converts_int_inputs() -> None:
    rec = RunRecord(
        fingerprint="b" * 64,
        license_refs=("license:cc-by-4.0",),
        data_version_ids=("2026-10-06",),
        costs=_costs(),
        metrics={"trade_count": Metric(value=100, tolerance=5)},
    )
    diffs = replay_check(rec, {"trade_count": 102})
    assert diffs[0].ok is True
    assert diffs[0].actual == Decimal("102")


def test_replay_check_flags_missing_and_unexpected_metrics() -> None:
    record = _record()
    diffs = replay_check(
        record,
        {"sharpe": Decimal("1.25"), "profit_factor": Decimal("1.8")},
    )

    by_name = {d.name: d for d in diffs}
    assert by_name["max_drawdown"].ok is False
    assert "missing" in by_name["max_drawdown"].reason
    assert by_name["profit_factor"].ok is False
    assert "unexpected" in by_name["profit_factor"].reason


def test_metric_diff_carries_expected_actual_tolerance() -> None:
    record = _record()
    diffs = replay_check(
        record,
        {"sharpe": Decimal("3.0"), "max_drawdown": Decimal("-0.18")},
    )
    sharpe = next(d for d in diffs if d.name == "sharpe")

    assert isinstance(sharpe, MetricDiff)
    assert sharpe.expected == Decimal("1.25")
    assert sharpe.actual == Decimal("3.0")
    assert sharpe.tolerance == Decimal("0.05")
