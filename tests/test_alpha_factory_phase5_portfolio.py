"""Unit tests for Alpha Factory Phase 5: Portfolio-aware selection and risk parity."""

from __future__ import annotations

from decimal import Decimal

from quantara.factory.portfolio_optimizer import (
    PortfolioCorrelationTracker,
    RiskParityWeightsResult,
)
from quantara.portfolio.governor import PortfolioCapitalGovernor


class TestPortfolioAwareSelection:
    """Test suite for Phase 5 portfolio-aware selection, concentration caps, and risk parity."""

    def test_marginal_sharpe_and_cvar_contribution(self) -> None:
        """Verify incremental Sharpe and CVaR calculations on candidate addition."""
        tracker = PortfolioCorrelationTracker(
            correlation_threshold=Decimal("0.60"),
            min_trade_overlap=5,
        )

        # Baseline portfolio strategy with steady positive returns
        strat1_returns = [
            Decimal("0.02"),
            Decimal("-0.01"),
            Decimal("0.03"),
            Decimal("-0.01"),
            Decimal("0.02"),
            Decimal("0.01"),
            Decimal("-0.02"),
            Decimal("0.03"),
            Decimal("0.01"),
            Decimal("0.02"),
        ]
        tracker.add_strategy(
            strategy_key="strat1",
            returns=strat1_returns,
            sharpe_ratio=Decimal("1.80"),
            archetype="MOMENTUM_BREAKOUT",
            instrument="EURUSD",
            session="LONDON",
        )

        # Candidate with diversifying positive returns
        candidate_returns = [
            Decimal("0.01"),
            Decimal("0.02"),
            Decimal("-0.005"),
            Decimal("0.02"),
            Decimal("0.01"),
            Decimal("0.015"),
            Decimal("0.01"),
            Decimal("-0.01"),
            Decimal("0.02"),
            Decimal("0.01"),
        ]

        result = tracker.check_candidate(
            candidate_key="cand_diversified",
            candidate_returns=candidate_returns,
            candidate_sharpe=Decimal("2.10"),
            candidate_archetype="MEAN_REVERSION",
            candidate_instrument="USDJPY",
            candidate_session="ASIAN",
        )

        assert result.is_accepted is True
        assert isinstance(result.incremental_sharpe, Decimal)
        assert isinstance(result.incremental_cvar, Decimal)
        assert isinstance(result.marginal_score, Decimal)
        assert result.max_correlation_with_existing < Decimal("0.60")

    def test_correlation_threshold_rejection(self) -> None:
        """Verify candidate is rejected when correlation with any active strategy exceeds 0.60."""
        tracker = PortfolioCorrelationTracker(
            correlation_threshold=Decimal("0.60"),
            min_trade_overlap=5,
        )

        returns_base = [Decimal("0.01") * Decimal(i) for i in range(1, 11)]
        tracker.add_strategy("strat_alpha", returns_base, Decimal("2.0"))

        # Candidate with almost identical return vector (correlation > 0.99)
        returns_clone = [r * Decimal("1.05") for r in returns_base]
        result = tracker.check_candidate(
            candidate_key="cand_clone",
            candidate_returns=returns_clone,
            candidate_sharpe=Decimal("2.0"),
        )

        assert result.is_accepted is False
        assert result.max_correlation_with_existing > Decimal("0.60")
        assert "strat_alpha" in result.correlated_strategies
        assert "correlation exceeds 0.6" in result.rejection_reason

    def test_marginal_cvar_increase_limit(self) -> None:
        """Verify candidate is rejected if marginal CVaR increase exceeds limit."""
        tracker = PortfolioCorrelationTracker(
            correlation_threshold=Decimal("0.90"),
            min_trade_overlap=5,
            max_cvar_increase=Decimal("0.01"),  # Max allowed tail risk degradation
        )

        # Mild returns for baseline
        strat1 = [Decimal("0.01")] * 10
        tracker.add_strategy("strat_safe", strat1, Decimal("1.5"))

        # Candidate with severe tail loss
        strat_toxic = [
            Decimal("-0.15"),
            Decimal("-0.20"),
            Decimal("-0.10"),
            Decimal("0.05"),
            Decimal("0.05"),
            Decimal("0.05"),
            Decimal("0.05"),
            Decimal("0.05"),
            Decimal("0.05"),
            Decimal("0.05"),
        ]

        result = tracker.check_candidate(
            candidate_key="cand_toxic",
            candidate_returns=strat_toxic,
            candidate_sharpe=Decimal("0.5"),
        )

        assert result.is_accepted is False
        assert "marginal CVaR increase" in result.rejection_reason

    def test_archetype_concentration_cap(self) -> None:
        """Verify any single archetype is capped at configurable share (default 30%)."""
        tracker = PortfolioCorrelationTracker(
            correlation_threshold=Decimal("0.99"),
            max_archetype_share=Decimal("0.30"),
            min_trade_overlap=3,
        )

        # Build a fleet with 3 strategies of different archetypes
        dummy_returns = [Decimal("0.01"), Decimal("-0.01"), Decimal("0.02"), Decimal("0.01")]
        tracker.add_strategy("s1", dummy_returns, Decimal("1.5"), archetype="ARLF", instrument="EURUSD", session="ASIAN")
        tracker.add_strategy("s2", dummy_returns, Decimal("1.5"), archetype="MOMENTUM", instrument="GBPUSD", session="LONDON")
        tracker.add_strategy("s3", dummy_returns, Decimal("1.5"), archetype="TREND", instrument="XAUUSD", session="NEW_YORK")

        # Adding a 2nd ARLF strategy would make ARLF 2/4 = 50% > 30%
        cand_returns = [Decimal("0.02"), Decimal("-0.005"), Decimal("0.015"), Decimal("0.01")]
        result = tracker.check_candidate(
            candidate_key="cand_arlf_2",
            candidate_returns=cand_returns,
            candidate_sharpe=Decimal("1.8"),
            candidate_archetype="ARLF",
            candidate_instrument="USDJPY",
            candidate_session="ASIAN",
        )

        assert result.is_accepted is False
        assert "archetype 'ARLF' fleet share" in result.rejection_reason
        assert "exceeds maximum allowed 30.0%" in result.rejection_reason

        # But adding a new distinct archetype (MEAN_REVERSION: 1/4 = 25% <= 30%) is accepted
        result_ok = tracker.check_candidate(
            candidate_key="cand_mr",
            candidate_returns=cand_returns,
            candidate_sharpe=Decimal("1.8"),
            candidate_archetype="MEAN_REVERSION",
            candidate_instrument="USDJPY",
            candidate_session="ASIAN",
        )
        assert result_ok.is_accepted is True

    def test_single_instrument_per_session_cap(self) -> None:
        """Verify rejection when candidate trades the same instrument in the same session."""
        tracker = PortfolioCorrelationTracker(min_trade_overlap=3)

        dummy_returns = [Decimal("0.01"), Decimal("-0.01"), Decimal("0.02"), Decimal("0.01")]
        tracker.add_strategy(
            "eurusd_london_trend",
            dummy_returns,
            Decimal("1.5"),
            archetype="TREND",
            instrument="EURUSD",
            session="LONDON",
        )

        cand_returns = [Decimal("0.02"), Decimal("0.01"), Decimal("-0.01"), Decimal("0.02")]

        # Case 1: Same instrument, SAME session -> REJECT
        res_conflict = tracker.check_candidate(
            candidate_key="eurusd_london_breakout",
            candidate_returns=cand_returns,
            candidate_sharpe=Decimal("1.6"),
            candidate_instrument="EURUSD",
            candidate_session="LONDON",
        )
        assert res_conflict.is_accepted is False
        assert "already active in session 'LONDON'" in res_conflict.rejection_reason
        assert "eurusd_london_trend" in res_conflict.rejection_reason

        # Case 2: Same instrument, DIFFERENT session -> ACCEPT
        res_diff_session = tracker.check_candidate(
            candidate_key="eurusd_asian_range",
            candidate_returns=cand_returns,
            candidate_sharpe=Decimal("1.6"),
            candidate_instrument="EURUSD",
            candidate_session="ASIAN",
        )
        assert res_diff_session.is_accepted is True

        # Case 3: Different instrument, SAME session -> ACCEPT
        res_diff_inst = tracker.check_candidate(
            candidate_key="gbpusd_london_breakout",
            candidate_returns=cand_returns,
            candidate_sharpe=Decimal("1.6"),
            candidate_instrument="GBPUSD",
            candidate_session="LONDON",
        )
        assert res_diff_inst.is_accepted is True

    def test_risk_parity_weighting_output(self) -> None:
        """Verify risk-parity weighting calculates inverse-volatility allocations normalized to 1.0."""
        tracker = PortfolioCorrelationTracker(min_trade_overlap=5)

        # High volatility asset: variance ~ 0.04
        high_vol_returns = [
            Decimal("0.05"),
            Decimal("-0.04"),
            Decimal("0.06"),
            Decimal("-0.05"),
            Decimal("0.04"),
            Decimal("-0.03"),
        ]
        # Low volatility asset: variance ~ 0.01
        low_vol_returns = [
            Decimal("0.01"),
            Decimal("-0.008"),
            Decimal("0.012"),
            Decimal("-0.01"),
            Decimal("0.009"),
            Decimal("-0.007"),
        ]

        tracker.add_strategy("strat_high_vol", high_vol_returns)
        tracker.add_strategy("strat_low_vol", low_vol_returns)

        rp_result = tracker.compute_risk_parity_weights(target_gross_leverage=Decimal("1.0"))

        assert isinstance(rp_result, RiskParityWeightsResult)
        assert "strat_high_vol" in rp_result.weights
        assert "strat_low_vol" in rp_result.weights

        # Lower volatility strategy must receive a higher weight
        assert rp_result.weights["strat_low_vol"] > rp_result.weights["strat_high_vol"]

        # Total weights sum to 1.0 (with precision quantization)
        total_weight = sum(rp_result.weights.values())
        assert abs(total_weight - Decimal("1.0")) <= Decimal("0.001")

        # Snapshot incorporates CVaR
        snapshot = tracker.get_portfolio_snapshot()
        assert snapshot.portfolio_cvar is not None

    def test_governor_consumes_suggested_weights_without_altering_fortress_limits(self) -> None:
        """Verify PortfolioCapitalGovernor can consume suggested weights while preserving FORTRESS limits."""
        gov = PortfolioCapitalGovernor(
            account_equity=Decimal("100000"),
            max_aggregate_risk_pct=Decimal("0.020"),
            max_single_instrument_risk_pct=Decimal("0.010"),
        )

        weights = {
            "strat_alpha": Decimal("0.3500"),
            "strat_beta": Decimal("0.6500"),
        }
        gov.consume_risk_parity_weights(weights)

        assert gov.suggested_weights["strat_alpha"] == Decimal("0.3500")
        assert gov.suggested_weights["strat_beta"] == Decimal("0.6500")

        # FORTRESS limits remain strictly unchanged
        assert gov.max_aggregate_risk_amount == Decimal("2000.000")
        assert gov.max_single_instrument_risk_amount == Decimal("1000.000")
