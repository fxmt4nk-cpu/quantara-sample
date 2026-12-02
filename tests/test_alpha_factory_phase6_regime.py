"""Unit tests for Alpha Factory Phase 6: Volatility Regime Detection and Conditioning."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from quantara.analytics.regime import (
    MarketRegime,
    RegimeExecutionGate,
    VolatilityRegimeDetector,
    partition_wfo_by_regime,
)
from quantara.judge.types import EvidencePacket, StrategyState
from quantara.market_data import NormalizedCandle, Timeframe


def _create_synthetic_candles(
    count: int = 300,
    base_price: Decimal = Decimal("1.1000"),
    bar_range: Decimal = Decimal("0.0010"),
    start_ns: int = 1_000_000_000,
    step_ns: int = 60_000_000_000,
) -> list[NormalizedCandle]:
    """Helper to generate sequential closed candles."""
    candles = []
    current_price = base_price
    inst_id = UUID("11111111-1111-4111-8111-111111111111")
    spec_id = UUID("22222222-2222-4222-8222-222222222222")
    src_id = UUID("33333333-3333-4333-8333-333333333333")
    map_id = UUID("44444444-4444-4444-8444-444444444444")
    run_id = UUID("55555555-5555-4555-8555-555555555555")

    for i in range(count):
        bar_start = start_ns + i * step_ns
        bar_end = bar_start + step_ns
        high = current_price + bar_range
        low = current_price - bar_range
        close = current_price + (bar_range / Decimal("2"))
        candles.append(
            NormalizedCandle(
                instrument_id=inst_id,
                specification_id=spec_id,
                source_id=src_id,
                mapping_id=map_id,
                run_id=run_id,
                timeframe=Timeframe.H1,
                bar_start_ns=bar_start,
                bar_end_ns=bar_end,
                open=current_price,
                high=high,
                low=low,
                close=close,
                volume=Decimal("100"),
            )
        )
        current_price = close
    return candles


class TestPhase6RegimeAwareness:
    """Test suite for Phase 6 volatility regime detection, partitioning, and execution gating."""

    def test_volatility_regime_detector_causality(self) -> None:
        """Verify detector classifies regimes into LOW_VOL, NORMAL, HIGH_VOL, or CRISIS strictly using closed bars."""
        detector = VolatilityRegimeDetector(short_lookback=20, long_lookback=252, bb_period=20)
        candles = _create_synthetic_candles(count=260)

        snapshot = detector.detect_regime(candles)
        assert snapshot.regime in (
            MarketRegime.LOW_VOL,
            MarketRegime.NORMAL,
            MarketRegime.HIGH_VOL,
            MarketRegime.CRISIS,
        )
        assert snapshot.lookback_bars == 252
        assert snapshot.timestamp_ns == candles[-1].bar_end_ns
        assert Decimal("0") <= snapshot.atr_percentile <= Decimal("1")
        assert Decimal("0") <= snapshot.bb_width_percentile <= Decimal("1")

    def test_partition_wfo_by_regime_validation(self) -> None:
        """Verify WFO test returns are partitioned by regime and valid_regimes gate is enforced."""
        detector = VolatilityRegimeDetector(short_lookback=20, long_lookback=50, bb_period=20)
        candles = _create_synthetic_candles(count=100)

        # 10 test return points mapped to timestamps of later candles
        test_returns = [
            (candles[50 + i].bar_end_ns, Decimal("0.015") if i % 2 == 0 else Decimal("0.005"))
            for i in range(10)
        ]

        result = partition_wfo_by_regime(
            test_period_returns=test_returns,
            candles=candles,
            detector=detector,
            min_trades=5,
        )

        assert isinstance(result.per_regime_sharpe, dict)
        assert isinstance(result.per_regime_trades, dict)
        assert sum(result.per_regime_trades.values()) == 10

        # Regimes with >= 5 trades and positive Sharpe are certified
        for r in result.valid_regimes:
            assert result.per_regime_trades[r] >= 5
            assert result.per_regime_sharpe[r] > Decimal("0")

    def test_regime_execution_gate_filtering(self) -> None:
        """Verify RegimeExecutionGate allows trading only in valid regimes and filters to FLAT elsewhere."""
        detector = VolatilityRegimeDetector(short_lookback=10, long_lookback=30, bb_period=10)
        candles = _create_synthetic_candles(count=50)

        current_regime = detector.detect_regime(candles[-30:]).regime

        # Case 1: Strategy certified in the current detected regime
        gate_active = RegimeExecutionGate(valid_regimes=[current_regime], detector=detector)
        assert gate_active.is_regime_active(candles) is True
        assert gate_active.filter_signal("BUY", candles) == "BUY"

        # Case 2: Strategy NOT certified in current regime -> FLAT
        other_regimes = [r for r in MarketRegime if r != current_regime]
        gate_inactive = RegimeExecutionGate(valid_regimes=other_regimes, detector=detector)
        assert gate_inactive.is_regime_active(candles) is False
        assert gate_inactive.filter_signal("BUY", candles) == "FLAT"

        # Case 3: Insufficient candle history -> Fail-closed FLAT
        short_candles = candles[:10]
        assert gate_active.is_regime_active(short_candles) is False
        assert gate_active.filter_signal("SELL", short_candles) == "FLAT"

    def test_evidence_packet_stores_valid_regimes(self) -> None:
        """Verify EvidencePacket captures valid_regimes and per_regime_metrics."""
        packet = EvidencePacket(
            strategy_id="strat_regime_test",
            structure_hash="hash_s",
            params_hash="hash_p",
            hypothesis_lineage_id=__import__("uuid").uuid4(),
            plan_hash="hash_plan",
            current_state=StrategyState.VALIDATED,
            target_state=StrategyState.ROBUSTNESS_TESTED,
            mean_test_sharpe=Decimal("1.75"),
            wfo_efficiency_ratio=Decimal("0.65"),
            placebo_passed=True,
            canary_passed=True,
            cost_stress_passed=True,
            valid_regimes=("LOW_VOL", "NORMAL"),
            per_regime_metrics={
                "LOW_VOL": {"sharpe": "1.80", "trades": 12},
                "NORMAL": {"sharpe": "1.50", "trades": 18},
                "HIGH_VOL": {"sharpe": "-0.20", "trades": 3},
                "CRISIS": {"sharpe": "0.0", "trades": 0},
            },
        )

        assert packet.valid_regimes == ("LOW_VOL", "NORMAL")
        assert packet.per_regime_metrics["LOW_VOL"]["trades"] == 12
        assert packet.per_regime_metrics["HIGH_VOL"]["sharpe"] == "-0.20"
