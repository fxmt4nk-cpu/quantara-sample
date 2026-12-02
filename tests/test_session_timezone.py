"""Tests for session timezone and instrument-aware evaluation (Phase 5)."""

from datetime import UTC, datetime

from quantara.factory.hypothesis_schema import (
    ConditionRule,
    StructuredHypothesis,
    compile_structured_hypothesis_to_spec,
)
from quantara.strategies.context import (
    SessionEvaluator,
    is_in_local_market_session,
    validate_theme_and_session_for_instrument,
)
from quantara.strategies.spec import SessionFilterSpec


def test_london_session_dst_transitions() -> None:
    """Verify London open window correctly handles summer BST and winter GMT."""
    spec = SessionFilterSpec(allowed_sessions=("LONDON_OPEN",))

    # Summer BST (UTC+1): 2026-07-15
    # 07:30 UTC -> 08:30 BST (Inside 08:00 - 11:00 London Open)
    summer_open = datetime(2026, 7, 15, 7, 30, tzinfo=UTC)
    assert SessionEvaluator.is_in_session(summer_open, spec) is True
    assert is_in_local_market_session(summer_open, "LONDON_OPEN") is True

    # 06:30 UTC -> 07:30 BST (Before 08:00 London Open)
    summer_early = datetime(2026, 7, 15, 6, 30, tzinfo=UTC)
    assert is_in_local_market_session(summer_early, "LONDON_OPEN") is False

    # Winter GMT (UTC+0): 2026-01-15
    # 08:30 UTC -> 08:30 GMT (Inside 08:00 - 11:00 London Open)
    winter_open = datetime(2026, 1, 15, 8, 30, tzinfo=UTC)
    assert SessionEvaluator.is_in_session(winter_open, spec) is True
    assert is_in_local_market_session(winter_open, "LONDON_OPEN") is True

    # 07:30 UTC -> 07:30 GMT (Before 08:00 London Open in winter)
    winter_early = datetime(2026, 1, 15, 7, 30, tzinfo=UTC)
    # Evaluator in local terms should recognize local time is 07:30 GMT
    assert is_in_local_market_session(winter_early, "LONDON_OPEN") is False


def test_new_york_session_dst_transitions() -> None:
    """Verify New York session correctly handles summer EDT and winter EST."""
    spec = SessionFilterSpec(allowed_sessions=("NY_OPEN",))

    # Summer EDT (UTC-4): 2026-07-15
    # 13:00 UTC -> 09:00 EDT (Inside 08:00 - 11:00 NY Open)
    summer_ny = datetime(2026, 7, 15, 13, 0, tzinfo=UTC)
    assert SessionEvaluator.is_in_session(summer_ny, spec) is True
    assert is_in_local_market_session(summer_ny, "NY_OPEN") is True

    # Winter EST (UTC-5): 2026-01-15
    # 14:00 UTC -> 09:00 EST (Inside 08:00 - 11:00 NY Open)
    winter_ny = datetime(2026, 1, 15, 14, 0, tzinfo=UTC)
    assert SessionEvaluator.is_in_session(winter_ny, spec) is True
    assert is_in_local_market_session(winter_ny, "NY_OPEN") is True


def test_asian_session_year_round() -> None:
    """Verify Tokyo session behaves consistently without DST."""
    spec = SessionFilterSpec(allowed_sessions=("ASIAN_SESSION",))

    # Tokyo is UTC+9 year-round
    # 02:00 UTC -> 11:00 JST (Inside 09:00 - 17:00 Asian session)
    dt_summer = datetime(2026, 7, 15, 2, 0, tzinfo=UTC)
    dt_winter = datetime(2026, 1, 15, 2, 0, tzinfo=UTC)
    assert SessionEvaluator.is_in_session(dt_summer, spec) is True
    assert SessionEvaluator.is_in_session(dt_winter, spec) is True
    assert is_in_local_market_session(dt_summer, "ASIAN_SESSION") is True
    assert is_in_local_market_session(dt_winter, "ASIAN_SESSION") is True

    # 10:00 UTC -> 19:00 JST (Outside Asian session)
    dt_closed = datetime(2026, 1, 15, 10, 0, tzinfo=UTC)
    assert is_in_local_market_session(dt_closed, "ASIAN_SESSION") is False


def test_crypto_session_normalization() -> None:
    """Verify that crypto instruments automatically normalize FX sessions to 24/7."""
    hypo = StructuredHypothesis(
        theme="LONDON_OPEN_LIQUIDITY_SWEEP",
        timeframe="M15",
        title="Crypto Test Sweep",
        rationale="Testing crypto session normalization",
        entry_trigger=ConditionRule(feature="close", operator="cross_above", threshold="ema_fast"),
        filters=[ConditionRule(feature="rsi", operator="gt", threshold=50)],
        session="london_open",
        parameters={"fast_period": 9, "slow_period": 21, "rsi_period": 14},
    )

    # Compiling for BTC/USD should decouple session constraint
    spec_btc = compile_structured_hypothesis_to_spec(hypo, "BTC/USD")
    assert spec_btc.context is None

    # Compiling for EUR/USD should preserve session constraint
    spec_eur = compile_structured_hypothesis_to_spec(hypo, "EUR/USD")
    assert spec_eur.context is not None
    assert spec_eur.context.session is not None
    assert "LONDON_OPEN" in spec_eur.context.session.allowed_sessions


def test_validate_theme_and_session_for_instrument() -> None:
    """Verify validation flags incompatible session/theme constraints for crypto."""
    valid, msg = validate_theme_and_session_for_instrument("LONDON_SWEEP", "LONDON_OPEN", "BTC/USD")
    assert valid is False
    assert "Invalid session constraint" in msg or "Invalid session/theme" in msg

    valid, msg = validate_theme_and_session_for_instrument("LONDON_SWEEP", "LONDON_OPEN", "EUR/USD")
    assert valid is True
    assert msg is None
