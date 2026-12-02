"""Deterministic Portfolio Capital Governor (Quantara v2.1).

Governs capital distribution, correlation-aware risk allocation, and exposure concentration
across personal and funded trading portfolios.
Preserves ADR-18 (Deterministic Risk Authority) and ADR-31 (Hard Drawdown Policy).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

from quantara.market_data import _as_decimal
from quantara.risk.kelly import (
    JointKellyAllocationRequest,
    JointKellyAllocationResult,
    JointKellyEngine,
    KellyCalculationRequest,
    KellyConfidenceStatus,
    KellyEngine,
)

logger = logging.getLogger("quantara.portfolio.governor")

__all__ = [
    "StrategyAllocationRequest",
    "AllocationDecision",
    "PortfolioCapitalGovernor",
]


@dataclass(frozen=True)
class StrategyAllocationRequest:
    """Request by an active strategy to reserve risk capital for a new order intent."""

    strategy_id: str
    symbol: str
    direction: str                     # "long" or "short"
    requested_risk_amount: Decimal
    stop_loss_pips: Decimal
    regime: str = "normal"
    win_probability: Decimal | None = None
    net_reward_risk: Decimal | None = None
    sample_size: int | None = None
    fractional_multiplier: Decimal = Decimal("0.25")

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "requested_risk_amount", _as_decimal(self.requested_risk_amount, field_name="requested_risk")
        )
        object.__setattr__(
            self, "stop_loss_pips", _as_decimal(self.stop_loss_pips, field_name="stop_loss_pips")
        )
        if self.win_probability is not None:
            object.__setattr__(
                self, "win_probability", _as_decimal(self.win_probability, field_name="win_probability")
            )
        if self.net_reward_risk is not None:
            object.__setattr__(
                self, "net_reward_risk", _as_decimal(self.net_reward_risk, field_name="net_reward_risk")
            )
        object.__setattr__(
            self, "fractional_multiplier", _as_decimal(self.fractional_multiplier, field_name="fractional_multiplier")
        )


@dataclass(frozen=True)
class AllocationDecision:
    """Deterministic verdict emitted by the Portfolio Capital Governor."""

    approved: bool
    allocated_risk_amount: Decimal
    scale_factor: Decimal              # 1.0 = 100%, 0.5 = 50% trim due to correlation, 0.0 = reject
    rejection_reason: str | None
    aggregate_open_risk: Decimal


class PortfolioCapitalGovernor:
    """Central capital allocation authority governing multi-strategy risk distribution."""

    def __init__(
        self,
        account_equity: Decimal,
        max_aggregate_risk_pct: Decimal = Decimal("0.020"),    # 2.0% max aggregate open risk
        max_single_instrument_risk_pct: Decimal = Decimal("0.010"), # 1.0% max risk per instrument
        max_currency_concentration_pct: Decimal = Decimal("0.015"), # 1.5% max risk on single currency
    ) -> None:
        self.account_equity = _as_decimal(account_equity, field_name="account_equity")
        self.max_aggregate_risk_pct = _as_decimal(max_aggregate_risk_pct, field_name="max_agg_risk")
        self.max_single_instrument_risk_pct = _as_decimal(max_single_instrument_risk_pct, field_name="max_inst_risk")
        self.max_currency_concentration_pct = _as_decimal(max_currency_concentration_pct, field_name="max_curr_risk")
        self.kelly_engine = KellyEngine(default_fractional_multiplier=Decimal("0.25"))
        self.joint_kelly_engine = JointKellyEngine()

        # Active state: reservations and current open positions
        self._open_positions: dict[str, StrategyAllocationRequest] = {}
        self._strategy_drawdowns: dict[str, Decimal] = {}
        self._suggested_weights: dict[str, Decimal] = {}

    def consume_risk_parity_weights(self, weights: Mapping[str, Decimal]) -> None:
        """Consume suggested risk-parity weights from Alpha Factory / portfolio optimizer without altering FORTRESS limits."""
        self._suggested_weights = {
            k: _as_decimal(v, field_name="weight") for k, v in weights.items()
        }
        logger.info(
            "Portfolio Capital Governor updated suggested weights for %d strategies",
            len(self._suggested_weights),
        )

    @property
    def suggested_weights(self) -> dict[str, Decimal]:
        """Return a copy of suggested risk-parity weights."""
        return dict(self._suggested_weights)

    @property
    def max_aggregate_risk_amount(self) -> Decimal:
        return self.account_equity * self.max_aggregate_risk_pct

    @property
    def max_single_instrument_risk_amount(self) -> Decimal:
        return self.account_equity * self.max_single_instrument_risk_pct

    @property
    def current_aggregate_open_risk(self) -> Decimal:
        return sum((pos.requested_risk_amount for pos in self._open_positions.values()), Decimal("0.0"))

    def register_position(self, trade_id: str, request: StrategyAllocationRequest) -> None:
        self._open_positions[trade_id] = request

    def release_position(self, trade_id: str) -> None:
        self._open_positions.pop(trade_id, None)

    def evaluate_allocation(self, request: StrategyAllocationRequest) -> AllocationDecision:
        """Evaluate and trim strategy capital request based on portfolio risk limits and correlation."""
        curr_risk = self.current_aggregate_open_risk
        req_risk = request.requested_risk_amount

        # 0. Adaptive Kelly Evaluation (if statistical edge metrics are provided)
        if (
            request.win_probability is not None
            and request.net_reward_risk is not None
            and request.sample_size is not None
        ):
            kelly_req = KellyCalculationRequest(
                strategy_id=request.strategy_id,
                win_probability=request.win_probability,
                net_reward_risk=request.net_reward_risk,
                sample_size=request.sample_size,
                fractional_multiplier=request.fractional_multiplier,
            )
            kelly_res = self.kelly_engine.evaluate(kelly_req)

            # If mathematically negative edge, veto trade immediately
            if kelly_res.confidence_status == KellyConfidenceStatus.NEGATIVE_EDGE:
                return AllocationDecision(
                    approved=False,
                    allocated_risk_amount=Decimal("0.0"),
                    scale_factor=Decimal("0.0"),
                    rejection_reason=f"Kelly negative edge: {kelly_res.rejection_reason}",
                    aggregate_open_risk=curr_risk,
                )
            # If qualified positive edge, dynamically calibrate proposed risk
            elif kelly_res.has_edge and kelly_res.confidence_status == KellyConfidenceStatus.QUALIFIED:
                kelly_risk_amount = (self.account_equity * kelly_res.proposed_risk_fraction).quantize(
                    Decimal("0.01"), rounding=ROUND_DOWN
                )
                # Bounded by strategy request and instrument limit
                req_risk = min(req_risk, kelly_risk_amount)

        # 1. Aggregate Open Risk Ceiling Check
        if curr_risk + req_risk > self.max_aggregate_risk_amount:
            remaining_headroom = max(Decimal("0.0"), self.max_aggregate_risk_amount - curr_risk)
            if remaining_headroom < req_risk * Decimal("0.5"):
                return AllocationDecision(
                    approved=False,
                    allocated_risk_amount=Decimal("0.0"),
                    scale_factor=Decimal("0.0"),
                    rejection_reason=f"Aggregate portfolio risk ceiling breached: ${curr_risk + req_risk:.2f} > ${self.max_aggregate_risk_amount:.2f}",
                    aggregate_open_risk=curr_risk,
                )
            # Trim risk to fit remaining headroom
            scale = (remaining_headroom / req_risk).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
            return AllocationDecision(
                approved=True,
                allocated_risk_amount=remaining_headroom,
                scale_factor=scale,
                rejection_reason=None,
                aggregate_open_risk=curr_risk + remaining_headroom,
            )

        # 1.1 Directional Conflict Firewall (Opposing Directions on Same Symbol)
        for open_pos in self._open_positions.values():
            if (
                open_pos.symbol.upper() == request.symbol.upper()
                and open_pos.direction.lower() != request.direction.lower()
            ):
                return AllocationDecision(
                    approved=False,
                    allocated_risk_amount=Decimal("0.0"),
                    scale_factor=Decimal("0.0"),
                    rejection_reason=(
                        f"Directional conflict: active open trade exists on {request.symbol} in opposing "
                        f"direction ({open_pos.direction.upper()} by {open_pos.strategy_id})"
                    ),
                    aggregate_open_risk=curr_risk,
                )

        # 1.2 Duplicate Strategy Position Guard
        for open_pos in self._open_positions.values():
            if (
                open_pos.symbol.upper() == request.symbol.upper()
                and open_pos.strategy_id == request.strategy_id
            ):
                return AllocationDecision(
                    approved=False,
                    allocated_risk_amount=Decimal("0.0"),
                    scale_factor=Decimal("0.0"),
                    rejection_reason=(
                        f"Duplicate position conflict: {request.strategy_id} already has an active trade on {request.symbol}"
                    ),
                    aggregate_open_risk=curr_risk,
                )

        # 2. Instrument Concentration Check
        current_instrument_risk = sum(
            (pos.requested_risk_amount for pos in self._open_positions.values() if pos.symbol == request.symbol),
            Decimal("0.0"),
        )
        if current_instrument_risk + req_risk > self.max_single_instrument_risk_amount:
            return AllocationDecision(
                approved=False,
                allocated_risk_amount=Decimal("0.0"),
                scale_factor=Decimal("0.0"),
                rejection_reason=f"Instrument {request.symbol} risk concentration limit reached: ${current_instrument_risk + req_risk:.2f} > ${self.max_single_instrument_risk_amount:.2f}",
                aggregate_open_risk=curr_risk,
            )

        # 3. Correlation Firewall (Check for duplicate USD exposures)
        # e.g., If both EURUSD Long and GBPUSD Long are open, reduce scaling to 75%
        scale_factor = Decimal("1.0")
        if "USD" in request.symbol:
            open_usd_trades = [pos for pos in self._open_positions.values() if "USD" in pos.symbol and pos.direction == request.direction]
            if len(open_usd_trades) >= 2:
                # 2 or more correlated trades in same direction -> trim allocation by 50%
                scale_factor = Decimal("0.50")
            elif len(open_usd_trades) == 1:
                # 1 correlated trade -> trim allocation to 75%
                scale_factor = Decimal("0.75")

        allocated_risk = (req_risk * scale_factor).quantize(Decimal("0.01"), rounding=ROUND_DOWN)

        return AllocationDecision(
            approved=True,
            allocated_risk_amount=allocated_risk,
            scale_factor=scale_factor,
            rejection_reason=None,
            aggregate_open_risk=curr_risk + allocated_risk,
        )

    def allocate_joint_kelly(
        self,
        strategy_ids: Sequence[str],
        expected_returns: Sequence[Decimal | float | str],
        covariance_matrix: Sequence[Sequence[Decimal | float | str]],
        fractional_multiplier: Decimal = Decimal("0.25"),
        max_individual_allocation: Decimal = Decimal("0.20"),
        max_gross_leverage: Decimal = Decimal("1.00"),
    ) -> JointKellyAllocationResult:
        """Calculate continuous joint Kelly portfolio allocations accounting for cross-strategy covariance."""
        req = JointKellyAllocationRequest(
            strategy_ids=tuple(strategy_ids),
            expected_returns=tuple(
                Decimal(str(r)) if isinstance(r, float) else _as_decimal(r, field_name="expected_return")
                for r in expected_returns
            ),
            covariance_matrix=tuple(
                tuple(
                    Decimal(str(v)) if isinstance(v, float) else _as_decimal(v, field_name="cov_val")
                    for v in row
                )
                for row in covariance_matrix
            ),
            fractional_multiplier=fractional_multiplier,
            max_individual_allocation=max_individual_allocation,
            max_gross_leverage=max_gross_leverage,
        )
        return self.joint_kelly_engine.calculate_joint_allocation(req)
