"""Tests for portfolio correlation tracking and optimization."""

from __future__ import annotations

from decimal import Decimal

import pytest

from quantara.factory.portfolio_optimizer import (
    PortfolioCorrelationTracker,
)


class TestPortfolioCorrelationTracker:
    """Test suite for PortfolioCorrelationTracker."""

    def test_initialization_valid(self) -> None:
        """Test valid initialization."""
        tracker = PortfolioCorrelationTracker(
            correlation_threshold=Decimal("0.6"),
            min_trade_overlap=10,
        )
        assert tracker.correlation_threshold == Decimal("0.6")
        assert tracker.min_trade_overlap == 10
        assert len(tracker.strategy_returns) == 0
        assert len(tracker.strategy_sharpe) == 0

    def test_initialization_invalid_threshold(self) -> None:
        """Test initialization with invalid correlation threshold."""
        with pytest.raises(ValueError, match="correlation_threshold must be between 0 and 1"):
            PortfolioCorrelationTracker(correlation_threshold=Decimal("1.5"))

        with pytest.raises(ValueError, match="correlation_threshold must be between 0 and 1"):
            PortfolioCorrelationTracker(correlation_threshold=Decimal("-0.1"))

    def test_initialization_invalid_min_overlap(self) -> None:
        """Test initialization with invalid min_trade_overlap."""
        with pytest.raises(ValueError, match="min_trade_overlap must be positive"):
            PortfolioCorrelationTracker(min_trade_overlap=0)

        with pytest.raises(ValueError, match="min_trade_overlap must be positive"):
            PortfolioCorrelationTracker(min_trade_overlap=-5)

    def test_add_strategy(self) -> None:
        """Test adding a strategy to the portfolio."""
        tracker = PortfolioCorrelationTracker()

        returns = [Decimal("0.01"), Decimal("-0.005"), Decimal("0.015")]
        tracker.add_strategy("strat_1", returns, Decimal("1.5"))

        assert "strat_1" in tracker.strategy_returns
        assert tracker.strategy_returns["strat_1"] == dict(enumerate(returns))
        assert tracker.strategy_sharpe["strat_1"] == Decimal("1.5")

    def test_add_duplicate_strategy(self) -> None:
        """Test adding a strategy that already exists (should update)."""
        tracker = PortfolioCorrelationTracker()

        returns_1 = [Decimal("0.01"), Decimal("-0.005")]
        tracker.add_strategy("strat_1", returns_1, Decimal("1.5"))

        returns_2 = [Decimal("0.02"), Decimal("-0.01"), Decimal("0.03")]
        tracker.add_strategy("strat_1", returns_2, Decimal("2.0"))

        assert tracker.strategy_returns["strat_1"] == dict(enumerate(returns_2))
        assert tracker.strategy_sharpe["strat_1"] == Decimal("2.0")

    def test_remove_strategy(self) -> None:
        """Test removing a strategy from the portfolio."""
        tracker = PortfolioCorrelationTracker()

        returns = [Decimal("0.01"), Decimal("-0.005")]
        tracker.add_strategy("strat_1", returns, Decimal("1.5"))

        assert "strat_1" in tracker.strategy_returns
        tracker.remove_strategy("strat_1")
        assert "strat_1" not in tracker.strategy_returns
        assert "strat_1" not in tracker.strategy_sharpe

    def test_remove_nonexistent_strategy(self) -> None:
        """Test removing a strategy that doesn't exist (should not error)."""
        tracker = PortfolioCorrelationTracker()
        tracker.remove_strategy("nonexistent")  # Should not raise

    def test_check_candidate_first_strategy(self) -> None:
        """Test checking candidate when portfolio is empty (should always accept)."""
        tracker = PortfolioCorrelationTracker()

        candidate_returns = [Decimal("0.01"), Decimal("-0.005"), Decimal("0.015")]
        result = tracker.check_candidate("candidate", candidate_returns, Decimal("1.8"))

        assert result.is_accepted is True
        assert result.max_correlation_with_existing == Decimal("0")
        assert len(result.correlated_strategies) == 0
        assert result.incremental_sharpe == Decimal("1.8")
        assert result.rejection_reason == ""

    def test_check_candidate_uncorrelated(self) -> None:
        """Test checking candidate with low correlation (should accept)."""
        tracker = PortfolioCorrelationTracker(correlation_threshold=Decimal("0.6"))

        # Add existing strategy with returns [0.01, -0.005, 0.015, 0.02, -0.01, ...]
        existing_returns = [
            Decimal("0.01"),
            Decimal("-0.005"),
            Decimal("0.015"),
            Decimal("0.02"),
            Decimal("-0.01"),
            Decimal("0.005"),
            Decimal("0.012"),
            Decimal("-0.008"),
            Decimal("0.018"),
            Decimal("0.003"),
            Decimal("-0.002"),
            Decimal("0.011"),
        ]
        tracker.add_strategy("existing_1", existing_returns, Decimal("1.5"))

        # Candidate with different pattern (low correlation)
        candidate_returns = [
            Decimal("-0.005"),
            Decimal("0.015"),
            Decimal("-0.01"),
            Decimal("0.005"),
            Decimal("0.02"),
            Decimal("-0.008"),
            Decimal("0.003"),
            Decimal("0.018"),
            Decimal("-0.002"),
            Decimal("0.011"),
            Decimal("0.01"),
            Decimal("0.012"),
        ]

        result = tracker.check_candidate("candidate", candidate_returns, Decimal("1.8"))

        assert result.is_accepted is True
        assert result.max_correlation_with_existing < Decimal("0.6")
        assert len(result.correlated_strategies) == 0
        assert result.rejection_reason == ""

    def test_check_candidate_highly_correlated(self) -> None:
        """Test checking candidate with high correlation (should reject)."""
        tracker = PortfolioCorrelationTracker(correlation_threshold=Decimal("0.6"))

        # Add existing strategy
        existing_returns = [
            Decimal("0.01"),
            Decimal("-0.005"),
            Decimal("0.015"),
            Decimal("0.02"),
            Decimal("-0.01"),
            Decimal("0.005"),
            Decimal("0.012"),
            Decimal("-0.008"),
            Decimal("0.018"),
            Decimal("0.003"),
            Decimal("-0.002"),
            Decimal("0.011"),
        ]
        tracker.add_strategy("existing_1", existing_returns, Decimal("1.5"))

        # Candidate with very similar pattern (high correlation)
        # Same pattern scaled by 1.1
        candidate_returns = [r * Decimal("1.1") for r in existing_returns]

        result = tracker.check_candidate("candidate", candidate_returns, Decimal("1.8"))

        assert result.is_accepted is False
        assert result.max_correlation_with_existing > Decimal("0.6")
        assert "existing_1" in result.correlated_strategies
        assert "correlation" in result.rejection_reason.lower()

    def test_check_candidate_insufficient_overlap(self) -> None:
        """Test checking candidate with insufficient trade overlap."""
        tracker = PortfolioCorrelationTracker(min_trade_overlap=10)

        # Existing strategy with only 5 trades
        existing_returns = [
            Decimal("0.01"),
            Decimal("-0.005"),
            Decimal("0.015"),
            Decimal("0.02"),
            Decimal("-0.01"),
        ]
        tracker.add_strategy("existing_1", existing_returns, Decimal("1.5"))

        # Candidate with 5 trades (below min_trade_overlap=10)
        candidate_returns = [
            Decimal("0.02"),
            Decimal("-0.01"),
            Decimal("0.025"),
            Decimal("0.03"),
            Decimal("-0.015"),
        ]

        result = tracker.check_candidate("candidate", candidate_returns, Decimal("1.8"))

        # Unknown correlation is not treated as diversification evidence.
        assert result.is_accepted is False
        assert result.max_correlation_with_existing == Decimal("0")
        assert "insufficient aligned returns" in result.rejection_reason

    def test_get_portfolio_snapshot_empty(self) -> None:
        """Test portfolio snapshot when portfolio is empty."""
        tracker = PortfolioCorrelationTracker()
        snapshot = tracker.get_portfolio_snapshot()

        assert snapshot.total_strategies == 0
        assert snapshot.portfolio_sharpe == Decimal("0")
        assert snapshot.mean_correlation == Decimal("0")
        assert snapshot.max_correlation == Decimal("0")
        assert snapshot.diversification_ratio == Decimal("0")

    def test_get_portfolio_snapshot_single_strategy(self) -> None:
        """Test portfolio snapshot with single strategy."""
        tracker = PortfolioCorrelationTracker()

        returns = [Decimal("0.01"), Decimal("-0.005"), Decimal("0.015")]
        tracker.add_strategy("strat_1", returns, Decimal("1.5"))

        snapshot = tracker.get_portfolio_snapshot()

        assert snapshot.total_strategies == 1
        assert snapshot.portfolio_sharpe == tracker._portfolio_sharpe(tracker.strategy_returns)
        assert snapshot.mean_correlation == Decimal("0")
        assert snapshot.max_correlation == Decimal("0")
        assert snapshot.diversification_ratio > Decimal("0")

    def test_get_portfolio_snapshot_multiple_strategies(self) -> None:
        """Test portfolio snapshot with multiple strategies."""
        tracker = PortfolioCorrelationTracker()

        # Add three strategies
        returns_1 = [
            Decimal("0.01"),
            Decimal("-0.005"),
            Decimal("0.015"),
            Decimal("0.02"),
            Decimal("-0.01"),
            Decimal("0.005"),
            Decimal("0.012"),
            Decimal("-0.008"),
            Decimal("0.018"),
            Decimal("0.003"),
        ]
        tracker.add_strategy("strat_1", returns_1, Decimal("1.5"))

        returns_2 = [
            Decimal("0.008"),
            Decimal("-0.003"),
            Decimal("0.012"),
            Decimal("0.015"),
            Decimal("-0.008"),
            Decimal("0.004"),
            Decimal("0.010"),
            Decimal("-0.006"),
            Decimal("0.014"),
            Decimal("0.002"),
        ]
        tracker.add_strategy("strat_2", returns_2, Decimal("1.3"))

        returns_3 = [
            Decimal("0.012"),
            Decimal("-0.006"),
            Decimal("0.018"),
            Decimal("0.025"),
            Decimal("-0.012"),
            Decimal("0.006"),
            Decimal("0.015"),
            Decimal("-0.009"),
            Decimal("0.020"),
            Decimal("0.004"),
        ]
        tracker.add_strategy("strat_3", returns_3, Decimal("1.7"))

        snapshot = tracker.get_portfolio_snapshot()

        assert snapshot.total_strategies == 3
        # Portfolio Sharpe comes from the synchronized equal-weight return stream.
        assert snapshot.portfolio_sharpe == tracker._portfolio_sharpe(tracker.strategy_returns)
        # Mean and max correlations should be computed
        assert snapshot.mean_correlation >= Decimal("0")
        assert snapshot.max_correlation >= snapshot.mean_correlation
        # Diversification ratio should be positive
        assert snapshot.diversification_ratio > Decimal("0")

    def test_correlation_uses_matching_timestamps_not_sequence_positions(self) -> None:
        tracker = PortfolioCorrelationTracker(min_trade_overlap=3)
        tracker.add_strategy(
            "existing",
            {1: Decimal("0.01"), 2: Decimal("0.02"), 3: Decimal("-0.01")},
            Decimal("1.0"),
        )
        result = tracker.check_candidate(
            "candidate",
            {1: Decimal("0.01"), 2: Decimal("-0.01"), 4: Decimal("0.02")},
            Decimal("1.0"),
        )
        assert result.is_accepted is False
        assert "insufficient aligned returns" in result.rejection_reason

    def test_candidate_incremental_sharpe_uses_portfolio_returns(self) -> None:
        tracker = PortfolioCorrelationTracker(min_trade_overlap=3)
        existing = {
            i: Decimal(value) for i, value in enumerate(("0.02", "-0.01", "0.03", "-0.02"), start=1)
        }
        candidate = {
            i: Decimal(value) for i, value in enumerate(("0.01", "0.01", "-0.01", "-0.01"), start=1)
        }
        tracker.add_strategy("existing", existing)
        result = tracker.check_candidate("candidate", candidate)
        assert result.is_accepted is True
        projected = tracker._portfolio_sharpe({**tracker.strategy_returns, "candidate": candidate})
        assert result.incremental_sharpe == projected - tracker._portfolio_sharpe(
            tracker.strategy_returns
        )

    def test_candidate_rejected_when_portfolio_returns_do_not_overlap(self) -> None:
        tracker = PortfolioCorrelationTracker(
            correlation_threshold=Decimal("1"),
            min_trade_overlap=3,
        )
        tracker.add_strategy("first", {1: Decimal("0.01"), 2: Decimal("-0.01"), 3: Decimal("0.02")})
        tracker.add_strategy(
            "second", {4: Decimal("0.01"), 5: Decimal("-0.01"), 6: Decimal("0.02")}
        )
        candidate = {
            1: Decimal("0.02"),
            2: Decimal("-0.02"),
            3: Decimal("0.03"),
            4: Decimal("0.02"),
            5: Decimal("-0.02"),
            6: Decimal("0.03"),
        }

        result = tracker.check_candidate("candidate", candidate)

        assert result.is_accepted is False
        assert "insufficient aligned returns to assess portfolio Sharpe" in result.rejection_reason

    def test_correlation_calculation_perfect_positive(self) -> None:
        """Test correlation calculation with perfectly correlated returns."""
        tracker = PortfolioCorrelationTracker()

        returns_a = [Decimal("0.01"), Decimal("0.02"), Decimal("0.03"), Decimal("0.04")] * 3
        returns_b = [Decimal("0.02"), Decimal("0.04"), Decimal("0.06"), Decimal("0.08")] * 3

        corr = tracker._compute_correlation(returns_a, returns_b)

        assert corr is not None
        # Should be very close to 1.0 (perfect positive correlation)
        assert corr > Decimal("0.99")

    def test_correlation_calculation_perfect_negative(self) -> None:
        """Test correlation calculation with perfectly negatively correlated returns."""
        tracker = PortfolioCorrelationTracker()

        returns_a = [Decimal("0.01"), Decimal("0.02"), Decimal("0.03"), Decimal("0.04")] * 3
        returns_b = [Decimal("-0.01"), Decimal("-0.02"), Decimal("-0.03"), Decimal("-0.04")] * 3

        corr = tracker._compute_correlation(returns_a, returns_b)

        assert corr is not None
        # Should be very close to -1.0 (perfect negative correlation)
        assert corr < Decimal("-0.99")

    def test_correlation_calculation_zero(self) -> None:
        """Test correlation calculation with uncorrelated returns."""
        tracker = PortfolioCorrelationTracker()

        # Orthogonal pattern
        returns_a = [Decimal("0.01"), Decimal("0.01"), Decimal("0.01"), Decimal("0.01")] * 3
        returns_b = [Decimal("0.02"), Decimal("-0.02"), Decimal("0.02"), Decimal("-0.02")] * 3

        corr = tracker._compute_correlation(returns_a, returns_b)

        assert corr is not None
        # Should be close to 0 (uncorrelated)
        # Correlation of constant series with varying series is 0
        assert abs(corr) < Decimal("0.1")

    def test_correlation_calculation_insufficient_data(self) -> None:
        """Test correlation calculation with insufficient overlapping trades."""
        tracker = PortfolioCorrelationTracker(min_trade_overlap=10)

        returns_a = [Decimal("0.01"), Decimal("0.02"), Decimal("0.03")]
        returns_b = [Decimal("0.02"), Decimal("0.04"), Decimal("0.06")]

        corr = tracker._compute_correlation(returns_a, returns_b)

        # Should return None due to insufficient overlap
        assert corr is None

    def test_decimal_precision_maintained(self) -> None:
        """Test that Decimal precision is maintained throughout calculations."""
        tracker = PortfolioCorrelationTracker()

        returns_1 = [Decimal("0.0123456789"), Decimal("-0.0098765432")] * 6
        tracker.add_strategy("strat_1", returns_1, Decimal("1.5"))

        returns_2 = [Decimal("0.0111111111"), Decimal("-0.0088888888")] * 6
        result = tracker.check_candidate("candidate", returns_2, Decimal("1.8"))

        # Verify all Decimal types preserved
        assert isinstance(result.max_correlation_with_existing, Decimal)
        assert isinstance(result.incremental_sharpe, Decimal)

        snapshot = tracker.get_portfolio_snapshot()
        assert isinstance(snapshot.portfolio_sharpe, Decimal)
        assert isinstance(snapshot.mean_correlation, Decimal)
        assert isinstance(snapshot.max_correlation, Decimal)
        assert isinstance(snapshot.diversification_ratio, Decimal)
