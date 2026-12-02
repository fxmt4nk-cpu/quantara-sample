"""Institutional market impact and execution slippage model (Phase 5, ADR-14)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from quantara.market_data import InstrumentSpecification, NormalizedCandle

__all__ = ["SlippageModel"]


class SlippageModel:
    """Models realistic market impact slippage based on volume, spread, and time."""

    def __init__(
        self,
        base_slippage_bps: Decimal = Decimal("2.0"),  # 2 basis points base
        volume_impact_factor: Decimal = Decimal("0.5"),
        asian_hours_penalty: Decimal = Decimal("1.5"),  # 50% worse during Asian session
    ) -> None:
        self.base_slippage_bps = base_slippage_bps
        self.volume_impact_factor = volume_impact_factor
        self.asian_hours_penalty = asian_hours_penalty

    def estimate_slippage(
        self,
        candle: NormalizedCandle,
        instrument: InstrumentSpecification,
        order_size_contracts: Decimal,
    ) -> Decimal:
        """Calculate absolute slippage in quote currency (always positive)."""
        high = Decimal(str(candle.high))
        low = Decimal(str(candle.low))
        mid_price = (high + low) / Decimal("2")
        base_slip = mid_price * self.base_slippage_bps / Decimal("10000")

        raw_vol = Decimal(str(candle.volume)) if candle.volume is not None else Decimal("100")
        vol = raw_vol if raw_vol > Decimal(0) else Decimal("100")
        volume_normalized = vol / Decimal("300")
        volume_multiplier = (
            Decimal("1") + (Decimal("1") - volume_normalized) * self.volume_impact_factor
        )
        volume_multiplier = max(Decimal("0.5"), min(Decimal("3.0"), volume_multiplier))

        bar_time = datetime.fromtimestamp(candle.bar_start_ns / 1_000_000_000, tz=UTC)
        hour_utc = bar_time.hour
        is_asian_session = 0 <= hour_utc < 9
        time_multiplier = self.asian_hours_penalty if is_asian_session else Decimal("1.0")

        size_multiplier = Decimal("1") + (order_size_contracts / Decimal("1.0")) * Decimal("0.1")

        total_slippage = base_slip * volume_multiplier * time_multiplier * size_multiplier

        tick = Decimal(str(instrument.tick_size))
        min_slip = tick * Decimal("5")
        max_slip = tick * Decimal("500")

        return max(min_slip, min(max_slip, total_slippage))
