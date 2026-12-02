"""Offline gold risk and closed multi-timeframe regression checks."""

from decimal import Decimal

import pytest

from quantara.trading.candles import aggregate_candles
from quantara.trading.setups import StrategyEvaluator, calculate_risk_position_size

D = Decimal


def candle(minute: int, price: str = "2300.12") -> list:
    p = D(price)
    return [
        minute * 60_000,
        str(p),
        str(p + D(".02")),
        str(p - D(".01")),
        str(p + D(".01")),
        "0.123456789",
        minute * 60_000 + 59_999,
    ]


@pytest.mark.parametrize("distance,risk", [(".10", "10"), (".01", "1")])
def test_gold_pip_and_tick_per_standard_lot(distance: str, risk: str) -> None:
    result = calculate_risk_position_size(
        "XAUUSD", D(risk) * 100, D("2300"), D("2300") - D(distance)
    )
    assert result.quantity == 1
    assert result.risk_amount_usd == D(risk)
    assert result.notional_usd == 230000


@pytest.mark.parametrize(
    "symbol,entry,stop,expected",
    [
        ("XAUUSD", "2300", "2299.50", ".01"),
        ("XAUUSD", "2300", "2299", "0"),
        ("EURUSD", "1.10", "1.0995", ".01"),
        ("EURUSD", "1.10", "1.099", "0"),
        ("USDJPY", "150", "149", "0"),
        ("BTCUSDT", "80000", "79750", ".002"),
        ("ETHUSDT", "2000", "1990", ".05"),
    ],
)
def test_fifty_dollar_account_budget(symbol, entry, stop, expected) -> None:
    result = calculate_risk_position_size(symbol, D("50"), D(entry), D(stop))
    assert result.quantity == D(expected)
    assert result.risk_amount_usd <= D(".50")


def test_sol_ban_enforced_in_sizing() -> None:
    with pytest.raises(ValueError, match="SOL"):
        calculate_risk_position_size("SOLUSDT", D("50"), D("100"), D("99"))


@pytest.mark.parametrize("field", ["account_balance", "risk_pct", "entry_price", "stop_loss"])
@pytest.mark.parametrize("bad", ["0", "-1", "NaN", "sNaN", "Infinity", "-Infinity"])
def test_invalid_sizing_fails_closed(field, bad) -> None:
    args = dict(
        symbol="XAUUSD",
        account_balance=D("50"),
        entry_price=D("2300"),
        stop_loss=D("2299"),
        risk_pct=D("1"),
    )
    args[field] = D(bad)
    result = calculate_risk_position_size(**args)
    assert result.quantity == result.risk_amount_usd == result.notional_usd == 0


def test_floor_and_no_rounded_up_budget() -> None:
    result = calculate_risk_position_size("XAUUSD", D("99.99"), D("2300"), D("2299"))
    assert result.quantity == 0  # $.9999 cannot fund .01 lot's $1 risk
    result = calculate_risk_position_size("XAUUSD", D("199"), D("2300"), D("2299"))
    assert result.quantity == D(".01")
    for stop in ("2300", "2299.999"):
        assert calculate_risk_position_size("XAUUSD", D("50"), D("2300"), D(stop)).quantity == 0
    assert (
        calculate_risk_position_size("XAUUSD", D("50"), D("2300"), D("2299.99"), D(".01")).quantity
        == 0
    )


def test_xauusd_founder_exception_floor() -> None:
    # Founder exception: Account >= $100 receives minimum 0.01 lot floor on XAUUSD
    result = calculate_risk_position_size(
        "XAUUSD",
        D("734.13"),
        D("3911.71"),
        D("3908.71"),
        risk_pct=D("0.75"),
        max_notional_pct=D("5.0"),
    )
    assert result.quantity == D("0.01")
    assert result.notional_usd == D("3911.71")


@pytest.mark.parametrize("minutes", [1, 5, 15])
def test_complete_bars_and_no_lookahead(minutes) -> None:
    rows = [candle(i, str(D("2300.12") + i)) for i in range(46)]
    result = aggregate_candles(rows, minutes, now_ms=45 * 60_000)
    assert len(result) == 45 // minutes
    first = result[0]
    assert first == [
        0,
        "2300.12",
        str(D("2300.14") + minutes - 1),
        "2300.11",
        str(D("2300.13") + minutes - 1),
        str(D("0.123456789") * minutes),
        minutes * 60_000 - 1,
    ]
    assert result[-1][6] == 45 * 60_000 - 1
    assert aggregate_candles(rows, minutes, now_ms=minutes * 60_000 - 1) == []
    assert len(aggregate_candles(rows, minutes, now_ms=minutes * 60_000)) == 1


def test_partial_edges_and_utc_midnight_alignment() -> None:
    rows = [candle(i) for i in range(1438, 1461)]
    result = aggregate_candles(rows, 15, now_ms=1461 * 60_000)
    assert len(result) == 1
    assert result[0][0] == 1440 * 60_000
    assert result[0][6] == 1455 * 60_000 - 1
    assert aggregate_candles([], 5, now_ms=0) == []


@pytest.mark.parametrize("indices", [[0, 1, 3, 4], [0, 1, 1, 2], [1, 0, 2], [0, 5]])
def test_gaps_duplicates_and_disorder_are_rejected(indices) -> None:
    with pytest.raises(ValueError, match="contiguous"):
        aggregate_candles([candle(i) for i in indices], 5, now_ms=600_000)


@pytest.mark.parametrize(
    "index,value", [(0, 1), (0, "0.5"), (6, 60000), (2, "NaN"), (2, "1"), (5, "-1")]
)
def test_malformed_candles_rejected(index, value) -> None:
    row = candle(0)
    row[index] = value
    with pytest.raises(ValueError):
        aggregate_candles([row], 1, now_ms=60_000)


@pytest.mark.parametrize("minutes", [0, 2, 30, True, 5.0])
def test_unsupported_timeframe(minutes) -> None:
    with pytest.raises(ValueError):
        aggregate_candles([], minutes)


def test_evaluator_timeframe_dedup_and_gold_prices() -> None:
    rows = [candle(i) for i in range(35)] + [candle(35, "2301.12")]
    default = StrategyEvaluator("XAUUSD")
    baseline = default.evaluate(rows)
    assert baseline
    assert all("[" not in s.strategy_name for s in baseline)
    assert default.evaluate(rows) == []
    for timeframe in ("M1", "M5", "M15"):
        evaluator = StrategyEvaluator("XAUUSD", timeframe=timeframe)
        setups = evaluator.evaluate(rows, account_balance=D("50"))
        assert setups
        assert all(s.strategy_name.endswith(f"[{timeframe}]") for s in setups)
        for setup in setups:
            assert setup.entry_price.as_tuple().exponent == -2
            assert setup.stop_loss.as_tuple().exponent == -2
            assert setup.take_profit.as_tuple().exponent == -2
            assert setup.quantity * abs(setup.entry_price - setup.stop_loss) * 100 <= D(".5")
        assert evaluator.evaluate(rows) == []
    # Namespace is explicit even if a caller reuses an evaluator for a new timeframe.
    default.timeframe = "M5"
    assert default.evaluate(rows)


@pytest.mark.parametrize("balance", ["0", "-1", "NaN", "Infinity"])
def test_evaluator_invalid_balance_does_not_use_default_lots(balance) -> None:
    rows = [candle(i) for i in range(35)] + [candle(35, "2301.12")]
    setups = StrategyEvaluator("XAUUSD").evaluate(rows, account_balance=D(balance))
    assert setups
    assert all(s.quantity == 0 for s in setups)
