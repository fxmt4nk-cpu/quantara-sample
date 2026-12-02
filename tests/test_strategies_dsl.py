"""Unit tests for Signal DSL operators and closed-bar evaluation (ADR-11)."""

from __future__ import annotations

from decimal import Decimal

from quantara.strategies.dsl import (
    evaluate_condition,
    evaluate_entry_rule,
    evaluate_exit_signal,
)
from quantara.strategies.spec import ConditionSpec, EntryRuleSpec, ExitRuleSpec


def test_cross_above_and_cross_below() -> None:
    # fast crosses above slow at index 2 (19 <= 20 and 22 > 21)
    # fast crosses below slow at index 4 (22 >= 21 and 18 < 22)
    fast = (
        Decimal("10"),
        Decimal("19"),
        Decimal("22"),
        Decimal("22"),
        Decimal("18"),
    )
    slow = (
        Decimal("15"),
        Decimal("20"),
        Decimal("21"),
        Decimal("21"),
        Decimal("22"),
    )

    series_map = {"fast": fast, "slow": slow}

    cross_up = ConditionSpec(op="cross_above", a="fast", b="slow")
    cross_down = ConditionSpec(op="cross_below", a="fast", b="slow")

    # index 0: insufficient history
    assert not evaluate_condition(cross_up, series_map, 0)
    assert not evaluate_condition(cross_down, series_map, 0)

    # index 1: fast 19 <= slow 20 (no cross up yet)
    assert not evaluate_condition(cross_up, series_map, 1)

    # index 2: fast crossed above slow
    assert evaluate_condition(cross_up, series_map, 2)
    assert not evaluate_condition(cross_down, series_map, 2)

    # index 3: fast still above slow, but not crossing this bar
    assert not evaluate_condition(cross_up, series_map, 3)

    # index 4: fast crossed below slow
    assert not evaluate_condition(cross_up, series_map, 4)
    assert evaluate_condition(cross_down, series_map, 4)


def test_comparisons_with_constant() -> None:
    rsi = (
        Decimal("50"),
        Decimal("28"),
        Decimal("35"),
        Decimal("72"),
        Decimal("65"),
    )
    series_map = {"rsi": rsi}

    oversold_cond = ConditionSpec(op="lt", a="rsi", b="30")
    overbought_cond = ConditionSpec(op="gt", a="rsi", b="70")

    assert not evaluate_condition(oversold_cond, series_map, 0)
    assert evaluate_condition(oversold_cond, series_map, 1)  # 28 < 30
    assert not evaluate_condition(oversold_cond, series_map, 2)

    assert evaluate_condition(overbought_cond, series_map, 3)  # 72 > 70
    assert not evaluate_condition(overbought_cond, series_map, 4)


def test_missing_stays_missing() -> None:
    # A None in the series must evaluate to False, never error
    fast = (Decimal("10"), None, Decimal("22"))
    slow = (Decimal("15"), Decimal("20"), Decimal("21"))
    series_map = {"fast": fast, "slow": slow}

    cond = ConditionSpec(op="cross_above", a="fast", b="slow")

    assert not evaluate_condition(cond, series_map, 1)
    # At index 2, prev_a was None, so cross cannot be determined
    assert not evaluate_condition(cond, series_map, 2)


def test_lag_evaluation() -> None:
    values = (Decimal("10"), Decimal("20"), Decimal("30"), Decimal("40"))
    series_map = {"x": values}

    # lag=1 at index 2 checks value at index 1 (20) > 15 -> True
    cond = ConditionSpec(op="gt", a="x", b="15", lag=1)
    assert evaluate_condition(cond, series_map, 2)

    # lag=2 at index 2 checks value at index 0 (10) > 15 -> False
    cond_lag2 = ConditionSpec(op="gt", a="x", b="15", lag=2)
    assert not evaluate_condition(cond_lag2, series_map, 2)


def test_entry_rule_with_filters() -> None:
    fast = (Decimal("10"), Decimal("19"), Decimal("22"))
    slow = (Decimal("15"), Decimal("20"), Decimal("21"))
    trend = (Decimal("100"), Decimal("105"), Decimal("110"))

    series_map = {"fast": fast, "slow": slow, "trend": trend}

    entry_pass = EntryRuleSpec(
        condition=ConditionSpec(op="cross_above", a="fast", b="slow"),
        filters=(ConditionSpec(op="gt", a="trend", b="100"),),
    )
    assert evaluate_entry_rule(entry_pass, series_map, 2)

    entry_fail_filter = EntryRuleSpec(
        condition=ConditionSpec(op="cross_above", a="fast", b="slow"),
        filters=(ConditionSpec(op="gt", a="trend", b="200"),),
    )
    assert not evaluate_entry_rule(entry_fail_filter, series_map, 2)


def test_forward_fold_invariance() -> None:
    # Evaluating bar i on full array vs sliced array [0..i] must be identical
    full_fast = (Decimal("10"), Decimal("19"), Decimal("22"), Decimal("18"), Decimal("25"))
    full_slow = (Decimal("15"), Decimal("20"), Decimal("21"), Decimal("22"), Decimal("23"))

    cond = ConditionSpec(op="cross_above", a="fast", b="slow")

    for i in range(len(full_fast)):
        full_map = {"fast": full_fast, "slow": full_slow}
        sliced_map = {"fast": full_fast[: i + 1], "slow": full_slow[: i + 1]}

        res_full = evaluate_condition(cond, full_map, i)
        res_sliced = evaluate_condition(cond, sliced_map, i)

        assert res_full == res_sliced


def test_evaluate_exit_signal() -> None:
    fast = (Decimal("10"), Decimal("19"), Decimal("18"))
    slow = (Decimal("15"), Decimal("15"), Decimal("20"))
    series_map = {"fast": fast, "slow": slow}

    exit_with_signal = ExitRuleSpec(signal=ConditionSpec(op="cross_below", a="fast", b="slow"))
    assert not evaluate_exit_signal(exit_with_signal, series_map, 1)
    assert evaluate_exit_signal(exit_with_signal, series_map, 2)

    exit_without_signal = ExitRuleSpec(signal=None)
    assert not evaluate_exit_signal(exit_without_signal, series_map, 2)


def test_sequential_then_rule_evaluation() -> None:
    # Bar 0: no setup, no trigger
    # Bar 1: setup occurs (sweep=1), trigger=0
    # Bar 2: trigger occurs (breakout=1), setup=0 -> THEN rule passes (B_t and A_{t-1})
    # Bar 3: trigger=1, but setup was at t-2 -> fails if max_lag=1, passes if max_lag=2
    sweep_series = (Decimal("0"), Decimal("1"), Decimal("0"), Decimal("0"))
    break_series = (Decimal("0"), Decimal("0"), Decimal("1"), Decimal("1"))
    series_map = {"sweep": sweep_series, "breakout": break_series}

    # Direct operand then rule: max_lag=1 (strictly t-1)
    then_strict = ConditionSpec(op="then", a="sweep", b="breakout", max_lag=1)
    assert not evaluate_condition(then_strict, series_map, 0)
    assert not evaluate_condition(then_strict, series_map, 1)
    assert evaluate_condition(then_strict, series_map, 2)
    assert not evaluate_condition(then_strict, series_map, 3)

    # Multi-lag then rule: max_lag=2 (t-1 or t-2)
    then_lag2 = ConditionSpec(op="then", a="sweep", b="breakout", max_lag=2)
    assert evaluate_condition(then_lag2, series_map, 2)
    assert evaluate_condition(then_lag2, series_map, 3)

    # Nested ConditionSpec then rule
    # Setup: fast > slow. Trigger: rsi < 30.
    fast = (Decimal("10"), Decimal("25"), Decimal("10"), Decimal("10"))
    slow = (Decimal("20"), Decimal("15"), Decimal("20"), Decimal("20"))
    rsi_s = (Decimal("50"), Decimal("50"), Decimal("25"), Decimal("50"))
    series_map2 = {"fast": fast, "slow": slow, "rsi": rsi_s}

    setup_spec = ConditionSpec(op="gt", a="fast", b="slow")
    trigger_spec = ConditionSpec(op="lt", a="rsi", b="30")
    nested_then = ConditionSpec(op="then", setup=setup_spec, trigger=trigger_spec, max_lag=1)

    assert not evaluate_condition(nested_then, series_map2, 1)  # trigger is False
    assert evaluate_condition(
        nested_then, series_map2, 2
    )  # setup was True at t=1, trigger is True at t=2
    assert not evaluate_condition(nested_then, series_map2, 3)  # trigger is False

    # Check serialization roundtrip
    d = nested_then.to_dict()
    assert d["op"] == "then"
    assert d["setup"]["op"] == "gt"
    assert d["trigger"]["op"] == "lt"


def test_neq_operator() -> None:
    series = (Decimal("1"), Decimal("0"), Decimal("-1"))
    series_map = {"bias": series}

    cond_neq = ConditionSpec(op="neq", a="bias", b="-1")
    assert evaluate_condition(cond_neq, series_map, 0)
    assert evaluate_condition(cond_neq, series_map, 1)
    assert not evaluate_condition(cond_neq, series_map, 2)


def test_operand_subfield_alias_resolution() -> None:
    series_map = {
        "ob_val.ob_high": (Decimal("1.1050"), Decimal("1.1060")),
        "ob_val.ob_low": (Decimal("1.0950"), Decimal("1.0960")),
        "ob_val.is_ob": (Decimal("1"), Decimal("0")),
    }
    # upper_trigger -> ob_high
    cond_upper = ConditionSpec(op="gt", a="close", b="ob_val.upper_trigger")
    series_map["close"] = (Decimal("1.1070"), Decimal("1.1000"))
    assert evaluate_condition(cond_upper, series_map, 0)
    assert not evaluate_condition(cond_upper, series_map, 1)

    # lower_trigger -> ob_low
    cond_lower = ConditionSpec(op="lt", a="close", b="ob_val.lower_trigger")
    series_map["close"] = (Decimal("1.0900"), Decimal("1.0970"))
    assert evaluate_condition(cond_lower, series_map, 0)
    assert not evaluate_condition(cond_lower, series_map, 1)


def test_bare_multi_output_indicator_resolution() -> None:
    series_map = {
        "order_block.is_ob": (Decimal("1"), Decimal("0")),
        "order_block.ob_high": (Decimal("1.1050"), Decimal("1.1060")),
        "order_block.ob_low": (Decimal("1.0950"), Decimal("1.0960")),
        "order_block.mean_threshold": (Decimal("1.1000"), Decimal("1.1010")),
        "slow_ema": (Decimal("1.0980"), Decimal("1.1020")),
    }
    # Bare 'order_block' should automatically resolve to 'order_block.mean_threshold'
    cond = ConditionSpec(op="gt", a="order_block", b="slow_ema")
    assert evaluate_condition(cond, series_map, 0)  # 1.1000 > 1.0980
    assert not evaluate_condition(cond, series_map, 1)  # 1.1010 < 1.1020


def test_unresolved_operand_returns_none_safely() -> None:
    series_map = {"close": (Decimal("1.1000"), Decimal("1.1050"))}
    cond = ConditionSpec(op="gt", a="close", b="nonexistent_indicator_xyz")
    # Must evaluate False without throwing an uncaught exception
    assert not evaluate_condition(cond, series_map, 0)
    assert not evaluate_condition(cond, series_map, 1)
