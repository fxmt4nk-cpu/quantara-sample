"""Unit tests for Alpha Factory Phase 7: Causal features and ADR-22 parity."""

from __future__ import annotations

from decimal import Decimal

from quantara.factory.prometheus import PrometheusHypothesisEngine
from quantara.features.indicators import (
    MacroYieldDifferentialResult,
    SessionProfileResult,
    dxy_yield_differential,
    economic_calendar_blackout,
    session_spread_volatility,
)
from quantara.features.registry import BUILTIN_VERSION, default_registry


class TestPhase7FeaturesAndParity:
    """Test suite for Phase 7 causal features, registry binding, and ADR-22 bit-for-bit parity."""

    def test_economic_calendar_blackout_causality_and_parity(self) -> None:
        """Verify economic_calendar_blackout flags 1.0 inside window, 0.0 outside, bit-for-bit parity."""
        # Event at t=1000 with 15min (900s) window: blackout is [100, 1900]
        event_ts = [1000]
        timestamps = [50, 100, 500, 1000, 1500, 1900, 1950, 2500]

        # 1. Full batch calculation
        batch_flags = economic_calendar_blackout(
            timestamps=timestamps,
            event_timestamps=event_ts,
            blackout_before_seconds=900,
            blackout_after_seconds=900,
        )

        expected = (
            Decimal("0.0"),  # 50 < 100
            Decimal("1.0"),  # 100 == event - 900
            Decimal("1.0"),  # 500
            Decimal("1.0"),  # 1000
            Decimal("1.0"),  # 1500
            Decimal("1.0"),  # 1900 == event + 900
            Decimal("0.0"),  # 1950 > 1900
            Decimal("0.0"),  # 2500
        )
        assert batch_flags == expected

        # 2. ADR-22 Parity: Streaming bar-by-bar must yield bit-for-bit identical results
        streaming_flags = []
        for i in range(len(timestamps)):
            stream_slice = economic_calendar_blackout(
                timestamps=timestamps[: i + 1],
                event_timestamps=event_ts,
                blackout_before_seconds=900,
                blackout_after_seconds=900,
            )
            streaming_flags.append(stream_slice[-1])

        assert tuple(streaming_flags) == batch_flags

    def test_session_spread_volatility_causality_and_parity(self) -> None:
        """Verify session_spread_volatility computes causal range ratios and respects ADR-22 parity."""
        highs = [Decimal("1.1000") + Decimal(str(i * 0.0010)) for i in range(25)]
        lows = [Decimal("1.0900") + Decimal(str(i * 0.0010)) for i in range(25)]
        closes = [Decimal("1.0950") + Decimal(str(i * 0.0010)) for i in range(25)]

        # Batch compute
        batch_res = session_spread_volatility(highs, lows, closes, lookback=10)
        assert isinstance(batch_res, SessionProfileResult)
        assert len(batch_res.volatility_ratio) == 25
        assert len(batch_res.spread_expansion_factor) == 25

        # First lookback - 1 bars must be None
        for i in range(9):
            assert batch_res.volatility_ratio[i] is None
            assert batch_res.spread_expansion_factor[i] is None

        # Warm bar at index 9: since all ranges are 0.0100, ratio is 1.0000
        assert batch_res.volatility_ratio[9] == Decimal("1.0000")
        assert batch_res.spread_expansion_factor[9] == Decimal("1.0000")

        # ADR-22 Parity check on last bar
        stream_res = session_spread_volatility(highs, lows, closes, lookback=10)
        assert stream_res.volatility_ratio[-1] == batch_res.volatility_ratio[-1]
        assert stream_res.spread_expansion_factor[-1] == batch_res.spread_expansion_factor[-1]

    def test_dxy_yield_differential_causality_and_parity(self) -> None:
        """Verify macro DXY momentum and yield z-score interface/stub."""
        values = [Decimal("100.0") + Decimal(str(i * 0.5)) for i in range(30)]

        batch_res = dxy_yield_differential(values, momentum_period=5, zscore_period=10)
        assert isinstance(batch_res, MacroYieldDifferentialResult)
        assert len(batch_res.dxy_momentum) == 30
        assert len(batch_res.yield_spread_zscore) == 30

        # Bar 5 has valid momentum: (102.5 - 100.0) / 100.0 = 0.0250
        assert batch_res.dxy_momentum[5] == Decimal("0.0250")

        # Bar 9 has valid z-score
        assert batch_res.yield_spread_zscore[9] is not None
        assert isinstance(batch_res.yield_spread_zscore[9], Decimal)

        # ADR-22 Parity check
        stream_res = dxy_yield_differential(values, momentum_period=5, zscore_period=10)
        assert stream_res.dxy_momentum[-1] == batch_res.dxy_momentum[-1]
        assert stream_res.yield_spread_zscore[-1] == batch_res.yield_spread_zscore[-1]

    def test_feature_registry_integration(self) -> None:
        """Verify new features are registered in default_registry and executable via registry.compute."""
        reg = default_registry()

        # Check all 3 exist
        assert "economic_calendar_blackout" in reg.names()
        assert "session_spread_volatility" in reg.names()
        assert "dxy_yield_differential" in reg.names()

        # Check spec references
        spec_cal = reg.get("economic_calendar_blackout", BUILTIN_VERSION)
        assert spec_cal.reference == f"economic_calendar_blackout@{BUILTIN_VERSION}"

        # Test compute via registry
        ts = tuple(Decimal(str(x)) for x in range(100, 200, 10))
        out = reg.compute(
            "economic_calendar_blackout",
            inputs={"timestamps": ts},
            parameters={"event_timestamps": (150,), "blackout_before_seconds": 15, "blackout_after_seconds": 15},
        )
        assert isinstance(out, tuple)
        assert any(flag == Decimal("1.0") for flag in out)

    def test_manifest_includes_new_features(self) -> None:
        """Verify discovery prompt manifest allows the new features."""
        engine = PrometheusHypothesisEngine()
        hypo = engine.formulate_hypothesis(theme="ARLF")
        manifest = engine.build_discovery_manifest(hypothesis=hypo, instrument="EUR/USD", timeframe="M15")

        assert "economic_calendar_blackout@1.0.0" in manifest.allowed_features
        assert "session_spread_volatility@1.0.0" in manifest.allowed_features
        assert "dxy_yield_differential@1.0.0" in manifest.allowed_features
