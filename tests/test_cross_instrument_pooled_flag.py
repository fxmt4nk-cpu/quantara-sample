"""Tests for ADR-38 cross-instrument pooled evaluation feature flag."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from quantara.validation.statistics import evaluate_cross_instrument_gate


def _daily_returns_series(daily_vals: list[Decimal], start_day: datetime | None = None) -> tuple[tuple[int, Decimal], ...]:
    t0 = start_day or datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    return tuple(
        (int((t0 + timedelta(days=i)).timestamp() * 1_000_000_000), val)
        for i, val in enumerate(daily_vals)
    )


def _mock_wfo(
    *,
    passes_walk_forward: bool,
    mean_test_sharpe: Decimal,
    total_test_trades: int,
    test_period_returns: tuple[tuple[int, Decimal], ...],
) -> SimpleNamespace:
    return SimpleNamespace(
        passes_walk_forward=passes_walk_forward,
        mean_test_sharpe=mean_test_sharpe,
        total_test_trades=total_test_trades,
        test_period_returns=test_period_returns,
    )


def test_strict_default_off_requires_per_peer_wfo_and_sharpe() -> None:
    steady = [Decimal("0.004") if i % 3 != 0 else Decimal("-0.001") for i in range(60)]
    peer = _mock_wfo(
        passes_walk_forward=False,  # One small fold failed per-fold check
        mean_test_sharpe=Decimal("0.65"),
        total_test_trades=45,
        test_period_returns=_daily_returns_series(steady),
    )

    ok_off, _ = evaluate_cross_instrument_gate(
        [("EUR/USD", peer)],
        min_cross_instruments=1,
        pooled_enabled=False,
    )
    assert ok_off is False

    ok_on, diag = evaluate_cross_instrument_gate(
        [("EUR/USD", peer)],
        min_cross_instruments=1,
        pooled_enabled=True,
    )
    assert ok_on is True
    assert Decimal(diag["pooled_peer_sharpe"]) >= Decimal("0.50")
    assert Decimal(diag["pooled_peer_ci_lower"]) > Decimal("0")


def test_pooled_mode_fails_closed_on_catastrophic_or_noisy_or_insufficient_peers() -> None:
    steady = [Decimal("0.004") if i % 3 != 0 else Decimal("-0.001") for i in range(60)]
    catastrophic = _mock_wfo(
        passes_walk_forward=False,
        mean_test_sharpe=Decimal("-0.60"),
        total_test_trades=40,
        test_period_returns=_daily_returns_series(steady),
    )
    ok_cat, d_cat = evaluate_cross_instrument_gate(
        [("USD/JPY", catastrophic)],
        min_cross_instruments=1,
        pooled_enabled=True,
    )
    assert ok_cat is False
    assert d_cat["reason"] == "PEER_NEGATIVE_SHARPE"

    # Zero-edge noisy coin flip should fail CI > 0 or Sharpe >= 0.50
    noisy = [Decimal("0.005") if i % 2 == 0 else Decimal("-0.005") for i in range(60)]
    noisy_peer = _mock_wfo(
        passes_walk_forward=False,
        mean_test_sharpe=Decimal("0.10"),
        total_test_trades=45,
        test_period_returns=_daily_returns_series(noisy),
    )
    ok_noisy, _ = evaluate_cross_instrument_gate(
        [("EUR/USD", noisy_peer)],
        min_cross_instruments=1,
        pooled_enabled=True,
    )
    assert ok_noisy is False

    # Missing peer count fails closed
    ok_missing, d_miss = evaluate_cross_instrument_gate(
        [("EUR/USD", noisy_peer)],
        min_cross_instruments=2,
        pooled_enabled=True,
    )
    assert ok_missing is False
    assert d_miss["reason"] == "INSUFFICIENT_PEERS"

    # Low combined peer trade count (< 30/peer) fails closed
    under_traded = _mock_wfo(
        passes_walk_forward=True,
        mean_test_sharpe=Decimal("2.0"),
        total_test_trades=12,
        test_period_returns=_daily_returns_series(steady),
    )
    ok_trades, d_trades = evaluate_cross_instrument_gate(
        [("EUR/USD", under_traded)],
        min_cross_instruments=1,
        pooled_enabled=True,
    )
    assert ok_trades is False
    assert d_trades["reason"] == "INSUFFICIENT_POOLED_PEER_TRADES"
