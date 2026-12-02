"""Declarative Signal DSL evaluation on closed bars (Phase 5, ADR-11)."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation

from quantara.strategies.errors import DSLEvaluationError
from quantara.strategies.spec import ConditionSpec, EntryRuleSpec, ExitRuleSpec

logger = logging.getLogger("quantara.strategies.dsl")

__all__ = [
    "evaluate_condition",
    "evaluate_entry_rule",
    "evaluate_exit_signal",
]


def _get_operand_value(
    operand: str,
    series_map: Mapping[str, Sequence[Decimal | None]],
    index: int,
) -> Decimal | None:
    """Resolve operand to a series observation at index or a parsed Decimal constant."""
    if operand in series_map:
        series = series_map[operand]
        if index < 0 or index >= len(series):
            return None
        return series[index]

    # Resolve price alias prefixes (e.g. ohlcv.close, ohlcv_close, bars.high)
    clean_op = operand.lstrip(".")
    if clean_op in series_map:
        series = series_map[clean_op]
        if index < 0 or index >= len(series):
            return None
        return series[index]

    # Resolve feature attributes if operand was given without prefix (e.g. long_signal, middle)
    for k, series in series_map.items():
        if k.endswith(f".{clean_op}"):
            if index < 0 or index >= len(series):
                return None
            return series[index]

    # Resolve bare multi-output indicator id without attribute (e.g. 'order_block' -> 'order_block.mean_threshold')
    matching_subkeys = [k for k in series_map if k.startswith(f"{clean_op}.") or f".{clean_op}." in k]
    if matching_subkeys:
        preferred = (
            "middle",
            "mean_threshold",
            "ob_high",
            "sweep_high",
            "swing_high",
            "is_ob",
            "long_signal",
            "signal",
        )
        chosen = None
        for pref in preferred:
            for sk in matching_subkeys:
                if sk.endswith(f".{pref}"):
                    chosen = sk
                    break
            if chosen:
                break
        if not chosen:
            chosen = matching_subkeys[0]
        series = series_map[chosen]
        if 0 <= index < len(series):
            return series[index]

    norm = operand.lower().replace(".", "_")
    for price_bar in ("close", "open", "high", "low", "volume"):
        if (
            norm
            in (
                f"ohlcv_{price_bar}",
                f"bars_{price_bar}",
                f"bar_{price_bar}",
                f"candle_{price_bar}",
                f"price_{price_bar}",
            )
            and price_bar in series_map
        ):
            series = series_map[price_bar]
            if index < 0 or index >= len(series):
                return None
            return series[index]
    if norm in ("ohlcv", "price", "prices", "candle", "bars") and "close" in series_map:
        series = series_map["close"]
        if index < 0 or index >= len(series):
            return None
        return series[index]

    # Resolve indicator subfield aliases (e.g. order_block.upper_trigger -> order_block.ob_high)
    if "." in operand:
        pref, sub = operand.split(".", 1)
        sub_lower = sub.lower()
        candidate_subs = []
        if any(w in sub_lower for w in ("upper_trigger", "upper", "top", "high", "resistance", "ceiling")):
            candidate_subs.extend(["ob_high", "sweep_high", "swing_high", "high", "upper"])
        elif any(w in sub_lower for w in ("lower_trigger", "lower", "bottom", "low", "support", "floor")):
            candidate_subs.extend(["ob_low", "sweep_low", "swing_low", "low", "lower"])
        elif any(w in sub_lower for w in ("signal", "trigger", "entry", "is_ob", "active")):
            candidate_subs.extend(["is_ob", "long_signal", "short_signal", "sweep_low", "sweep_high", "signal"])

        for cand in candidate_subs:
            alias_key = f"{pref}.{cand}"
            if alias_key in series_map:
                series = series_map[alias_key]
                if 0 <= index < len(series):
                    return series[index]
            for k, series in series_map.items():
                if k.startswith(f"{pref}.") and k.endswith(f".{cand}"):
                    if 0 <= index < len(series):
                        return series[index]

    # Try interpreting operand as a numeric constant or semantic constant
    SEMANTIC_DECIMALS = {
        "aligned": Decimal("1"),
        "bullish": Decimal("1"),
        "bearish": Decimal("-1"),
        "unaligned": Decimal("0"),
        "neutral": Decimal("0"),
        "true": Decimal("1"),
        "false": Decimal("0"),
        "long": Decimal("1"),
        "short": Decimal("-1"),
    }
    norm_op = operand.lower().strip()
    if norm_op in SEMANTIC_DECIMALS:
        return SEMANTIC_DECIMALS[norm_op]

    try:
        dec = Decimal(operand)
        if dec.is_finite():
            return dec
    except (InvalidOperation, ValueError):
        pass

    logger.debug("Operand '%s' not found in feature inputs; treating as missing observation.", operand)
    return None


def evaluate_condition(
    condition: ConditionSpec,
    series_map: Mapping[str, Sequence[Decimal | None]],
    index: int,
) -> bool:
    """Evaluate a ConditionSpec at a specific closed bar index.

    Closed-bar invariant: Evaluates strictly using historical data at or before `index`.
    Missing-stays-missing: If any observation is None or undefined, returns False.
    """
    t = index - condition.lag
    if t < 0:
        return False

    op = condition.op

    if op == "then":
        # Sequential Stolgo-style AST rule (trigger_t AND setup_{t-k} for k in [1..max_lag])
        # Trigger must evaluate true at closed bar t.
        # Setup must have evaluated true at any bar in [t - max_lag, t - 1].
        if t < 1:
            return False

        # 1. Evaluate trigger at closed bar t
        if condition.trigger is not None:
            trigger_ok = evaluate_condition(condition.trigger, series_map, t)
        else:
            val_b = _get_operand_value(condition.b, series_map, t)
            trigger_ok = bool(val_b is not None and val_b > Decimal("0"))

        if not trigger_ok:
            return False

        # 2. Evaluate setup in trailing lag window [t - max_lag, t - 1]
        max_lag = max(1, condition.max_lag)
        for lag in range(1, max_lag + 1):
            prev_idx = t - lag
            if prev_idx < 0:
                break
            if condition.setup is not None:
                if evaluate_condition(condition.setup, series_map, prev_idx):
                    return True
            else:
                val_a = _get_operand_value(condition.a, series_map, prev_idx)
                if val_a is not None and val_a > Decimal("0"):
                    return True

        return False

    if op in ("cross_above", "cross_below"):
        if t < 1:
            return False  # Need previous bar to detect a cross

        curr_a = _get_operand_value(condition.a, series_map, t)
        curr_b = _get_operand_value(condition.b, series_map, t)
        prev_a = _get_operand_value(condition.a, series_map, t - 1)
        prev_b = _get_operand_value(condition.b, series_map, t - 1)

        if curr_a is None or curr_b is None or prev_a is None or prev_b is None:
            return False

        if op == "cross_above":
            return bool(prev_a <= prev_b and curr_a > curr_b)
        else:  # cross_below
            return bool(prev_a >= prev_b and curr_a < curr_b)

    curr_a = _get_operand_value(condition.a, series_map, t)
    curr_b = _get_operand_value(condition.b, series_map, t)

    if curr_a is None or curr_b is None:
        return False

    if op == "gt":
        return bool(curr_a > curr_b)
    if op == "gte":
        return bool(curr_a >= curr_b)
    if op == "lt":
        return bool(curr_a < curr_b)
    if op == "lte":
        return bool(curr_a <= curr_b)
    if op == "eq":
        return bool(curr_a == curr_b)
    if op == "neq":
        return bool(curr_a != curr_b)

    raise DSLEvaluationError(f"Unsupported operator '{op}'")


def evaluate_entry_rule(
    entry: EntryRuleSpec,
    series_map: Mapping[str, Sequence[Decimal | None]],
    index: int,
) -> bool:
    """Evaluate entry condition and all optional filters."""
    if not evaluate_condition(entry.condition, series_map, index):
        return False
    return all(evaluate_condition(filt, series_map, index) for filt in entry.filters)


def evaluate_exit_signal(
    exit_rule: ExitRuleSpec,
    series_map: Mapping[str, Sequence[Decimal | None]],
    index: int,
) -> bool:
    """Evaluate exit signal condition if defined."""
    if exit_rule.signal is None:
        return False
    return evaluate_condition(exit_rule.signal, series_map, index)
