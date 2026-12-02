"""Real-time FeatureContext engine ensuring bit-for-bit parity (Phase 6 M2 / ADR-22)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from quantara.features.cache import prepare_feature_cache
from quantara.features.registry import FeatureRegistry, default_registry
from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit
from quantara.strategies.spec import StrategySpec

__all__ = ["RealtimeFeatureEngine", "BarAccumulator"]


@dataclass
class BarAccumulator:
    """Accumulates real-time trades and quotes into finalized closed bars (OHLCV)."""

    instrument_id: UUID
    timeframe: Timeframe
    bar_start_ns: int
    bar_end_ns: int
    open: Decimal | None = None
    high: Decimal | None = None
    low: Decimal | None = None
    close: Decimal | None = None
    volume: Decimal = Decimal("0")
    is_closed: bool = False

    def update_trade(self, price: Decimal, quantity: Decimal, timestamp_ns: int) -> bool:
        """Update bar with a trade. Returns True if trade belongs in this bar."""
        if timestamp_ns < self.bar_start_ns or timestamp_ns >= self.bar_end_ns:
            return False

        if self.open is None:
            self.open = price
            self.high = price
            self.low = price
            self.close = price
        else:
            if price > (self.high or price):
                self.high = price
            if price < (self.low or price):
                self.low = price
            self.close = price

        self.volume += quantity
        return True

    def to_candle(self) -> NormalizedCandle | None:
        """Convert finalized bar into canonical NormalizedCandle."""
        if self.open is None or self.high is None or self.low is None or self.close is None:
            return None

        from datetime import UTC, datetime
        from uuid import uuid4

        return NormalizedCandle(
            instrument_id=self.instrument_id,
            specification_id=uuid4(),
            source_id=uuid4(),
            mapping_id=uuid4(),
            run_id=uuid4(),
            timeframe=self.timeframe,
            bar_start_ns=self.bar_start_ns,
            bar_end_ns=self.bar_end_ns,
            open=self.open,
            high=self.high,
            low=self.low,
            close=self.close,
            volume=self.volume,
            volume_unit=VolumeUnit.BASE,
            availability_time=datetime.now(UTC),
            ingestion_time=datetime.now(UTC),
        )


class RealtimeFeatureEngine:
    """Computes real-time feature contexts reusing the exact Phase 5 feature registry and logic."""

    def __init__(self, registry: FeatureRegistry | None = None) -> None:
        self.registry = registry or default_registry()

    def build_feature_context(
        self,
        spec: StrategySpec,
        candles: list[NormalizedCandle],
    ) -> dict[str, Decimal | None]:
        """Compute indicator values at the latest closed bar, bit-for-bit identical to Phase 5."""
        if not candles:
            return {}

        cache = prepare_feature_cache(spec, candles, registry=self.registry)
        latest_idx = len(candles) - 1
        return {k: v[latest_idx] for k, v in cache.items()}
