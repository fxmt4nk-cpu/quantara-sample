"""Unit tests for theme variety, instrument compatibility, and bandit allocation (Phase 6)."""

from collections import Counter

from quantara.factory.bandit import (
    CANONICAL_THEMES,
    CellBanditAllocator,
    ResearchCell,
    get_compatible_themes_for_symbol,
)


def test_compatible_themes_per_instrument() -> None:
    """Verify instrument-theme compatibility constraints."""
    # FX pairs should have all 8 canonical themes
    eur_themes = get_compatible_themes_for_symbol("EUR/USD")
    assert len(eur_themes) == 8
    assert set(eur_themes) == set(CANONICAL_THEMES)

    gbp_themes = get_compatible_themes_for_symbol("GBP/USD")
    assert len(gbp_themes) == 8
    assert set(gbp_themes) == set(CANONICAL_THEMES)

    # USD/JPY should exclude London open sweep
    jpy_themes = get_compatible_themes_for_symbol("USD/JPY")
    assert "LONDON_OPEN_LIQUIDITY_SWEEP" not in jpy_themes
    assert "ASIAN_RANGE_MEAN_REVERSION" in jpy_themes
    assert "TREND_PULLBACK" in jpy_themes

    # XAU/USD (Gold) should have London sweep, trend, volatility, carry, sweep break
    xau_themes = get_compatible_themes_for_symbol("XAU/USD")
    assert "LONDON_OPEN_LIQUIDITY_SWEEP" in xau_themes
    assert "VOLATILITY_EXPANSION" in xau_themes
    assert "ASIAN_RANGE_MEAN_REVERSION" not in xau_themes

    # Crypto (BTC/USD, ETH/USD) should only have 24/7 regimes (no session starvation)
    btc_themes = get_compatible_themes_for_symbol("BTC/USD")
    assert "LONDON_OPEN_LIQUIDITY_SWEEP" not in btc_themes
    assert "ASIAN_RANGE_MEAN_REVERSION" not in btc_themes
    assert "TREND_PULLBACK" in btc_themes
    assert "VOLATILITY_EXPANSION" in btc_themes
    assert "MTF_TREND_CONTINUATION" in btc_themes

    eth_themes = get_compatible_themes_for_symbol("ETH/USD")
    assert btc_themes == eth_themes


def test_bandit_tiered_rewards() -> None:
    """Verify tiered reward calculations matching Phase 6 specification."""
    # 1. Zero signals -> 0.0
    r_zero = CellBanditAllocator.compute_reward(
        total_trades=0,
        preflight_passed=False,
    )
    assert r_zero == 0.0

    # 2. Preflight pass -> 0.1
    r_preflight = CellBanditAllocator.compute_reward(
        total_trades=35,
        preflight_passed=True,
        fold_sharpe_positive=False,
        wfo_passed=False,
    )
    assert r_preflight == 0.1

    # 3. Fold Sharpe > 0 -> 0.3
    r_sharpe = CellBanditAllocator.compute_reward(
        total_trades=42,
        preflight_passed=True,
        fold_sharpe_positive=True,
        wfo_passed=False,
    )
    assert r_sharpe == 0.3

    # 4. WFO pass -> 1.0
    r_wfo = CellBanditAllocator.compute_reward(
        total_trades=50,
        preflight_passed=True,
        fold_sharpe_positive=True,
        wfo_passed=True,
    )
    assert r_wfo == 1.0


def test_bandit_sampling_distribution_no_monopoly() -> None:
    """Verify 1,000 draws from bandit allocator produce all compatible themes without monopoly."""
    # Test on EUR/USD grid
    eur_themes = get_compatible_themes_for_symbol("EUR/USD")
    cells = [ResearchCell(symbol="EUR/USD", timeframe="15m", theme=th) for th in eur_themes]

    bandit = CellBanditAllocator(
        cells=cells,
        exploration_floor=0.25,
        seed=42,
    )

    draws: list[str] = []
    for _ in range(1000):
        c = bandit.select_cell()
        draws.append(c.theme)
        # Simulate varying rewards to test adaptation
        bandit.record_outcome(c, reward=0.1)

    counts = Counter(draws)
    # Every compatible theme must be sampled
    for th in eur_themes:
        assert th in counts, f"Theme {th} was never sampled!"
        assert counts[th] >= 15, f"Theme {th} was starved ({counts[th]} pulls < 15)"

    # No single theme should hold an overwhelming monopoly (>50% of pulls)
    max_count = max(counts.values())
    max_share = max_count / 1000.0
    assert max_share < 0.50, f"Theme monopoly detected: {max_share:.2%}"


def test_crypto_bandit_sampling_variety() -> None:
    """Verify crypto grid samples across all 24/7 compatible themes."""
    btc_themes = get_compatible_themes_for_symbol("BTC/USD")
    cells = [ResearchCell(symbol="BTC/USD", timeframe="15m", theme=th) for th in btc_themes]

    bandit = CellBanditAllocator(
        cells=cells,
        exploration_floor=0.25,
        seed=123,
    )

    draws: list[str] = [bandit.select_cell().theme for _ in range(500)]
    counts = Counter(draws)

    for th in btc_themes:
        assert counts[th] >= 10, f"Crypto theme {th} was starved"
