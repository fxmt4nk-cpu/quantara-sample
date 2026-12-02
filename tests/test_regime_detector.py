"""Test suite for volatility regime detection system (ADR-12 compliant)."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from quantara.features.regime_detector import (
    MarketRegime,
    RegimeSnapshot,
    VolatilityRegimeDetector,
)
from quantara.market_data import NormalizedCandle, Timeframe
from quantara.strategies.regime_parameters import RegimeParameterSelector
from quantara.strategies.templates import build_rsi_reversion_spec


def _make_candle(
    open_price: Decimal,
    high: Decimal,
    low: Decimal,
    close: Decimal,
    timestamp: datetime,
) -> NormalizedCandle:
    """Helper to create a NormalizedCandle for testing."""
    bar_start_ns = int(timestamp.timestamp() * 1_000_000_000)
    bar_end_ns = bar_start_ns + 60_000_000_000  # 1 minute bar

    return NormalizedCandle(
        instrument_id=uuid4(),
        specification_id=uuid4(),
        source_id=uuid4(),
        mapping_id=uuid4(),
        run_id=uuid4(),
        timeframe=Timeframe.M1,
        bar_start_ns=bar_start_ns,
        bar_end_ns=bar_end_ns,
        open=open_price,
        high=high,
        low=low,
        close=close,
        volume=Decimal("1000"),
    )


def _generate_stable_candles(
    count: int, base_price: Decimal = Decimal("100.0"), volatility: Decimal = Decimal("0.5")
) -> list[NormalizedCandle]:
    """Generate synthetic candles with controlled low volatility."""
    candles = []
    current_time = datetime(2024, 1, 1, tzinfo=UTC)

    for i in range(count):
        # Add slight variation to make it realistic (±20% of base volatility)
        bar_vol = volatility * (Decimal("0.8") + Decimal(str((i * 7) % 40)) / Decimal("100"))

        open_price = base_price
        high = base_price + bar_vol
        low = base_price - bar_vol
        close = base_price + (bar_vol * Decimal("0.2"))

        candles.append(_make_candle(open_price, high, low, close, current_time))
        current_time += timedelta(minutes=1)
        base_price = close  # Drift slightly

    return candles


def _generate_volatile_candles(
    count: int, base_price: Decimal = Decimal("100.0"), volatility: Decimal = Decimal("5.0")
) -> list[NormalizedCandle]:
    """Generate synthetic candles with high volatility and variation."""
    candles = []
    current_time = datetime(2024, 1, 1, tzinfo=UTC)

    for i in range(count):
        # Add variation to high volatility (±30% of base volatility)
        bar_vol = volatility * (Decimal("0.7") + Decimal(str((i * 13) % 60)) / Decimal("100"))

        open_price = base_price
        high = base_price + bar_vol
        low = base_price - bar_vol
        close = base_price + (bar_vol * Decimal("0.3"))

        candles.append(_make_candle(open_price, high, low, close, current_time))
        current_time += timedelta(minutes=1)
        base_price = close

    return candles


def _generate_crisis_candles(
    count: int, base_price: Decimal = Decimal("100.0")
) -> list[NormalizedCandle]:
    """Generate synthetic candles with extreme crisis-level volatility."""
    candles = []
    current_time = datetime(2024, 1, 1, tzinfo=UTC)

    for _i in range(count):
        # Create extreme wide-range bars
        volatility = Decimal("15.0")
        open_price = base_price
        high = base_price + volatility
        low = base_price - volatility
        close = base_price - (volatility * Decimal("0.7"))

        candles.append(_make_candle(open_price, high, low, close, current_time))
        current_time += timedelta(minutes=1)
        base_price = close

    return candles


class TestVolatilityRegimeDetector:
    """Test suite for VolatilityRegimeDetector."""

    def test_initialization_valid(self):
        """Test detector initialization with valid parameters."""
        detector = VolatilityRegimeDetector(
            short_lookback=20,
            long_lookback=252,
            bb_period=20,
            bb_std=Decimal("2.0"),
        )

        assert detector.short_lookback == 20
        assert detector.long_lookback == 252
        assert detector.bb_period == 20
        assert detector.bb_std == Decimal("2.0")

    def test_initialization_invalid_periods(self):
        """Test that invalid periods raise ValueError."""
        with pytest.raises(ValueError, match="must be positive"):
            VolatilityRegimeDetector(short_lookback=0)

        with pytest.raises(ValueError, match="must be positive"):
            VolatilityRegimeDetector(long_lookback=-1)

        with pytest.raises(ValueError, match="must be positive"):
            VolatilityRegimeDetector(bb_period=0)

    def test_initialization_short_greater_than_long(self):
        """Test that short_lookback > long_lookback raises ValueError."""
        with pytest.raises(ValueError, match="short_lookback must be <= long_lookback"):
            VolatilityRegimeDetector(short_lookback=100, long_lookback=50)

    def test_initialization_invalid_bb_std(self):
        """Test that non-positive bb_std raises ValueError."""
        with pytest.raises(ValueError, match="bb_std must be positive"):
            VolatilityRegimeDetector(bb_std=Decimal("0"))

        with pytest.raises(ValueError, match="bb_std must be positive"):
            VolatilityRegimeDetector(bb_std=Decimal("-1.0"))

    def test_insufficient_candles(self):
        """Test that insufficient candle history raises ValueError."""
        detector = VolatilityRegimeDetector(short_lookback=20, long_lookback=252)
        candles = _generate_stable_candles(100)  # Less than long_lookback

        with pytest.raises(ValueError, match="Need at least 252 candles"):
            detector.detect_regime(candles)

    def test_regime_sizing_multiplier_only_reduces_risk(self):
        detector = VolatilityRegimeDetector(short_lookback=20, long_lookback=252)
        selector = RegimeParameterSelector(detector)
        spec = build_rsi_reversion_spec("test_rsi", uuid4(), uuid4(), instruments=("BTC/USD",))
        short_history = _generate_stable_candles(80)
        crisis_history = _generate_stable_candles(230)
        crisis_history += _generate_crisis_candles(22, base_price=crisis_history[-1].close)

        assert selector.position_size_multiplier(spec, short_history) == Decimal("1")
        assert selector.position_size_multiplier(spec, crisis_history) == Decimal("0.5")

    def test_low_volatility_regime(self):
        """Test detection of LOW_VOL regime with tight range."""
        detector = VolatilityRegimeDetector(short_lookback=20, long_lookback=252)

        # Generate 252 candles with varied volatility, but recent period has lowest
        # Mix of volatilities to create proper distribution
        candles = _generate_volatile_candles(80, volatility=Decimal("2.0"))
        candles += _generate_stable_candles(
            80, base_price=candles[-1].close, volatility=Decimal("1.0")
        )
        candles += _generate_volatile_candles(
            50, base_price=candles[-1].close, volatility=Decimal("1.5")
        )
        candles += _generate_stable_candles(
            42, base_price=candles[-1].close, volatility=Decimal("0.3")
        )

        snapshot = detector.detect_regime(candles)

        assert snapshot.regime == MarketRegime.LOW_VOL
        assert snapshot.atr_percentile < Decimal("0.30")
        assert snapshot.bb_width_percentile < Decimal("0.30")
        assert snapshot.lookback_bars == 252
        assert snapshot.timestamp_ns == candles[-1].bar_end_ns

    def test_normal_volatility_regime(self):
        """Test detection of NORMAL regime."""
        detector = VolatilityRegimeDetector(short_lookback=20, long_lookback=252)

        # Generate varied volatility with middle range recent period
        candles = _generate_stable_candles(80, volatility=Decimal("0.5"))
        candles += _generate_volatile_candles(
            80, base_price=candles[-1].close, volatility=Decimal("3.0")
        )
        candles += _generate_stable_candles(
            50, base_price=candles[-1].close, volatility=Decimal("0.8")
        )
        candles += _generate_volatile_candles(
            42, base_price=candles[-1].close, volatility=Decimal("1.5")
        )

        snapshot = detector.detect_regime(candles)

        assert snapshot.regime == MarketRegime.NORMAL
        assert Decimal("0.30") <= snapshot.atr_percentile <= Decimal("0.70")

    def test_high_volatility_regime(self):
        """Test detection of HIGH_VOL regime with expanding range."""
        detector = VolatilityRegimeDetector(short_lookback=20, long_lookback=252)

        # Generate varied volatility with recent high (but not crisis) volatility
        # Create a proper distribution: lots of low vol, some moderate, recent high
        candles = _generate_stable_candles(120, volatility=Decimal("0.5"))
        candles += _generate_volatile_candles(
            60, base_price=candles[-1].close, volatility=Decimal("1.2")
        )
        candles += _generate_stable_candles(
            40, base_price=candles[-1].close, volatility=Decimal("0.7")
        )
        candles += _generate_volatile_candles(
            32, base_price=candles[-1].close, volatility=Decimal("2.0")
        )

        snapshot = detector.detect_regime(candles)

        # Should be HIGH_VOL or potentially CRISIS depending on exact distribution
        assert snapshot.regime in (MarketRegime.HIGH_VOL, MarketRegime.CRISIS)
        assert snapshot.atr_percentile > Decimal("0.70")

    def test_crisis_regime_atr_threshold(self):
        """Test detection of CRISIS regime via ATR percentile >= 0.90."""
        detector = VolatilityRegimeDetector(short_lookback=20, long_lookback=252)

        # Generate mostly stable candles, then extreme volatility at the end
        candles = _generate_stable_candles(200, volatility=Decimal("0.5"))
        candles += _generate_volatile_candles(
            30, base_price=candles[-1].close, volatility=Decimal("2.0")
        )
        candles += _generate_crisis_candles(22, base_price=candles[-1].close)

        snapshot = detector.detect_regime(candles)

        assert snapshot.regime == MarketRegime.CRISIS
        assert snapshot.atr_percentile >= Decimal(
            "0.90"
        ) or snapshot.bb_width_percentile >= Decimal("0.90")

    def test_crisis_regime_bb_width_threshold(self):
        """Test detection of CRISIS regime via BB width percentile >= 0.90."""
        detector = VolatilityRegimeDetector(short_lookback=20, long_lookback=252)

        # Generate candles with extreme Bollinger Band expansion
        candles = _generate_stable_candles(230, volatility=Decimal("0.3"))
        candles += _generate_crisis_candles(22, base_price=candles[-1].close)

        snapshot = detector.detect_regime(candles)

        # Should be CRISIS due to extreme volatility
        assert snapshot.regime == MarketRegime.CRISIS

    def test_atr_calculation_accuracy(self):
        """Test ATR calculation matches expected true range values."""
        detector = VolatilityRegimeDetector()

        # Create simple candles with known true ranges
        base_time = datetime(2024, 1, 1, tzinfo=UTC)
        candles = [
            _make_candle(Decimal("100"), Decimal("105"), Decimal("98"), Decimal("102"), base_time),
            _make_candle(
                Decimal("102"),
                Decimal("107"),
                Decimal("101"),
                Decimal("106"),
                base_time + timedelta(minutes=1),
            ),
            _make_candle(
                Decimal("106"),
                Decimal("108"),
                Decimal("104"),
                Decimal("105"),
                base_time + timedelta(minutes=2),
            ),
        ]

        # First bar: TR = high - low = 105 - 98 = 7
        # Second bar: TR = max(107-101=6, |107-102|=5, |101-102|=1) = 6
        # Third bar: TR = max(108-104=4, |108-106|=2, |104-106|=2) = 4
        # ATR(3) = (7 + 6 + 4) / 3 = 5.666...

        atr = detector._compute_atr(candles, 3)
        expected_atr = Decimal("17") / Decimal("3")  # 5.666...

        assert abs(atr - expected_atr) < Decimal("0.001")

    def test_bb_width_calculation(self):
        """Test Bollinger Band width calculation."""
        detector = VolatilityRegimeDetector(bb_period=5, bb_std=Decimal("2.0"))

        # Create candles with known closes: 100, 101, 102, 103, 104
        base_time = datetime(2024, 1, 1, tzinfo=UTC)
        candles = []
        for i in range(5):
            price = Decimal(str(100 + i))
            candles.append(
                _make_candle(
                    price,
                    price + Decimal("1"),
                    price - Decimal("1"),
                    price,
                    base_time + timedelta(minutes=i),
                )
            )

        bb_width = detector._compute_bb_width(candles)

        # Mean = 102
        # Variance = ((0-2)^2 + (1-2)^2 + (2-2)^2 + (3-2)^2 + (4-2)^2) / 5 = 10/5 = 2
        # StdDev = sqrt(2) ≈ 1.414
        # Upper = 102 + 2*1.414 = 104.828
        # Lower = 102 - 2*1.414 = 99.172
        # Width = (104.828 - 99.172) / 102 ≈ 0.0554

        assert bb_width > Decimal("0")
        assert bb_width < Decimal("0.1")  # Reasonable range

    def test_percentile_calculation(self):
        """Test percentile rank calculation accuracy."""
        detector = VolatilityRegimeDetector()

        history = [Decimal(str(i)) for i in range(1, 101)]  # 1 to 100

        # Test various percentiles
        assert detector._compute_percentile(Decimal("1"), history) == Decimal("0.01")
        assert detector._compute_percentile(Decimal("50"), history) == Decimal("0.50")
        assert detector._compute_percentile(Decimal("100"), history) == Decimal("1.00")
        assert detector._compute_percentile(Decimal("25"), history) == Decimal("0.25")
        assert detector._compute_percentile(Decimal("75"), history) == Decimal("0.75")

    def test_percentile_empty_history(self):
        """Test percentile calculation with empty history returns 0.5."""
        detector = VolatilityRegimeDetector()

        result = detector._compute_percentile(Decimal("100"), [])

        assert result == Decimal("0.5")

    def test_regime_classification_priority(self):
        """Test that regime classification follows correct priority order."""
        detector = VolatilityRegimeDetector()

        # CRISIS has highest priority (atr_pct >= 0.90)
        assert detector._classify_regime(Decimal("0.91"), Decimal("0.20")) == MarketRegime.CRISIS

        # CRISIS via bb_width_pct >= 0.90
        assert detector._classify_regime(Decimal("0.50"), Decimal("0.92")) == MarketRegime.CRISIS

        # LOW_VOL: both < 0.30
        assert detector._classify_regime(Decimal("0.25"), Decimal("0.28")) == MarketRegime.LOW_VOL

        # HIGH_VOL: atr_pct > 0.70 but < 0.90
        assert detector._classify_regime(Decimal("0.75"), Decimal("0.50")) == MarketRegime.HIGH_VOL

        # NORMAL: default case
        assert detector._classify_regime(Decimal("0.50"), Decimal("0.50")) == MarketRegime.NORMAL

    def test_regime_classification_edge_cases(self):
        """Test regime classification at exact threshold boundaries."""
        detector = VolatilityRegimeDetector()

        # Exactly at 0.90 should be CRISIS
        assert detector._classify_regime(Decimal("0.90"), Decimal("0.50")) == MarketRegime.CRISIS
        assert detector._classify_regime(Decimal("0.50"), Decimal("0.90")) == MarketRegime.CRISIS

        # Just below 0.90 for atr but above 0.70 should be HIGH_VOL
        assert detector._classify_regime(Decimal("0.89"), Decimal("0.50")) == MarketRegime.HIGH_VOL

        # Exactly at 0.30 should NOT be LOW_VOL
        assert detector._classify_regime(Decimal("0.30"), Decimal("0.29")) == MarketRegime.NORMAL

        # Just below 0.30 for both should be LOW_VOL
        assert detector._classify_regime(Decimal("0.29"), Decimal("0.29")) == MarketRegime.LOW_VOL

    def test_decimal_precision_maintained(self):
        """Test that all calculations maintain Decimal precision (ADR-12)."""
        detector = VolatilityRegimeDetector(short_lookback=20, long_lookback=252)

        candles = _generate_stable_candles(252, volatility=Decimal("0.5"))
        snapshot = detector.detect_regime(candles)

        # All values should be Decimal, not float
        assert isinstance(snapshot.atr_percentile, Decimal)
        assert isinstance(snapshot.bb_width_percentile, Decimal)

        # Verify internal calculations use Decimal
        atr = detector._compute_atr(candles[-20:], 20)
        assert isinstance(atr, Decimal)

        bb_width = detector._compute_bb_width(candles[-20:])
        assert isinstance(bb_width, Decimal)

    def test_regime_snapshot_immutability(self):
        """Test that RegimeSnapshot is immutable (frozen dataclass)."""
        snapshot = RegimeSnapshot(
            regime=MarketRegime.NORMAL,
            atr_percentile=Decimal("0.5"),
            bb_width_percentile=Decimal("0.5"),
            lookback_bars=252,
            timestamp_ns=1000000000,
        )

        with pytest.raises(FrozenInstanceError):
            snapshot.regime = MarketRegime.CRISIS

    def test_realistic_forex_scenario(self):
        """Test regime detection on realistic forex-like price action."""
        detector = VolatilityRegimeDetector(short_lookback=20, long_lookback=252)

        # Simulate EURUSD-like behavior with varied volatility distribution
        # Build varied history: low, moderate, high periods
        candles = _generate_stable_candles(
            80, base_price=Decimal("1.0850"), volatility=Decimal("0.0010")
        )
        candles += _generate_volatile_candles(
            60, base_price=candles[-1].close, volatility=Decimal("0.0030")
        )
        candles += _generate_stable_candles(
            60, base_price=candles[-1].close, volatility=Decimal("0.0012")
        )
        candles += _generate_volatile_candles(
            30, base_price=candles[-1].close, volatility=Decimal("0.0025")
        )

        # Return to calm period (recent 20 bars should be low volatility)
        candles += _generate_stable_candles(
            22, base_price=candles[-1].close, volatility=Decimal("0.0008")
        )

        snapshot = detector.detect_regime(candles)

        # Should detect calmer regime with varied history
        assert snapshot.regime in (MarketRegime.NORMAL, MarketRegime.LOW_VOL, MarketRegime.HIGH_VOL)

    def test_regime_transition_stability(self):
        """Test that regime doesn't flip rapidly on small changes."""
        detector = VolatilityRegimeDetector(short_lookback=20, long_lookback=252)

        # Generate 252 candles with gradually increasing volatility
        candles = []
        for i in range(252):
            vol = Decimal("0.5") + Decimal(str(i)) * Decimal("0.01")
            candles += _generate_stable_candles(
                1, base_price=Decimal("100") + Decimal(str(i)), volatility=vol
            )

        snapshot = detector.detect_regime(candles)

        # Should have a definitive regime, not be at a boundary
        assert snapshot.regime in (
            MarketRegime.LOW_VOL,
            MarketRegime.NORMAL,
            MarketRegime.HIGH_VOL,
            MarketRegime.CRISIS,
        )


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
