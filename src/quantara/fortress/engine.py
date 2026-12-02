"""FORTRESS Pre-Trade Risk Firewall (Phase 6 M3 / ADR-18)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from quantara.chronos.types import DataQualityStatus, MarketState
from quantara.fortress.kill_switch import KillSwitchManager
from quantara.fortress.stoploss_guard import StoplossGuard
from quantara.fortress.turbulence import TurbulenceCalculator, TurbulenceEvaluation
from quantara.fortress.types import (
    AccountRiskSnapshot,
    ApprovedOrderIntent,
    FortressPolicyConfig,
    KillSwitchState,
    OrderIntent,
    OrderType,
    RiskDecisionVerdict,
    RiskEvaluationResult,
    RiskRejectionReason,
)

__all__ = ["FortressRiskEngine"]


class FortressRiskEngine:
    """Pre-trade deterministic firewall evaluating 5 tiers of risk before order release."""

    def __init__(
        self,
        config: FortressPolicyConfig | None = None,
        kill_switch: KillSwitchManager | None = None,
        stoploss_guard: StoplossGuard | None = None,
        turbulence: TurbulenceCalculator | None = None,
    ) -> None:
        self.config = config or FortressPolicyConfig()
        self.kill_switch = kill_switch or KillSwitchManager()
        self.stoploss_guard = stoploss_guard or StoplossGuard(
            max_consecutive_losses=self.config.stoploss_guard_max_losses,
            window_seconds=self.config.stoploss_guard_window_seconds,
            cooldown_seconds=self.config.stoploss_guard_cooldown_seconds,
        )
        self.turbulence = turbulence or TurbulenceCalculator(
            warning_threshold=self.config.turbulence_warning_threshold,
            critical_threshold=self.config.turbulence_critical_threshold,
        )
        self._instrument_regimes: dict[str, str] = {}

    def update_brooks_regime(
        self,
        instrument_id: str | UUID,
        regime: str,
    ) -> None:
        """Register or update current Al Brooks Market Cycle regime for an instrument."""
        self._instrument_regimes[str(instrument_id)] = str(regime).lower()

    def evaluate_intent(
        self,
        intent: OrderIntent,
        account: AccountRiskSnapshot,
        market_state: MarketState,
    ) -> RiskEvaluationResult:
        """Deterministically evaluate incoming OrderIntent against all 5 risk tiers."""
        # 1. System Tier: Kill Switch Check
        if not self.kill_switch.allows_new_opening_orders:
            return RiskEvaluationResult(
                verdict=RiskDecisionVerdict.REJECT,
                reason=RiskRejectionReason.KILL_SWITCH_ACTIVE,
                details=f"Current kill-switch state: {self.kill_switch.current_state.value}",
            )

        # 1.1 Cooldown Tier: StoplossGuard Protection
        if self.config.enable_stoploss_guard:
            is_locked, unlock_time = self.stoploss_guard.is_locked(
                intent.instrument_id, now=intent.signal_timestamp
            )
            if is_locked and unlock_time is not None:
                return RiskEvaluationResult(
                    verdict=RiskDecisionVerdict.REJECT,
                    reason=RiskRejectionReason.STOPLOSS_GUARD_COOLDOWN,
                    details=(
                        f"StoplossGuard cooldown active for instrument {intent.instrument_id} "
                        f"until {unlock_time.isoformat()} after consecutive stop-outs"
                    ),
                )

        # 1.2 Multi-Asset Systemic Tier: FinRL Turbulence Index
        if self.config.enable_turbulence_filter:
            is_critical, turb_val = self.turbulence.is_critical()
            if is_critical:
                return RiskEvaluationResult(
                    verdict=RiskDecisionVerdict.REJECT,
                    reason=RiskRejectionReason.TURBULENCE_CRITICAL,
                    details=(
                        f"Financial turbulence {turb_val} exceeds critical threshold "
                        f"{self.config.turbulence_critical_threshold} (systemic dislocation)"
                    ),
                )

        # 1.3 Market Cycle Tier: Al Brooks Regime Filter (Spike -> Channel -> Range)
        if self.config.enable_brooks_regime_filter:
            regime = market_state.brooks_regime or self._instrument_regimes.get(
                str(intent.instrument_id)
            )
            if regime:
                reg_clean = str(regime).lower()
                strat_type = (intent.strategy_type or "").lower()
                if "breakout" in strat_type and reg_clean == "range":
                    return RiskEvaluationResult(
                        verdict=RiskDecisionVerdict.REJECT,
                        reason=RiskRejectionReason.REGIME_MISMATCH,
                        details=(
                            "Trend breakout order rejected: "
                            "Al Brooks regime is RANGE (high whipsaw risk)"
                        ),
                    )
                if "mean_reversion" in strat_type and reg_clean == "spike":
                    return RiskEvaluationResult(
                        verdict=RiskDecisionVerdict.REJECT,
                        reason=RiskRejectionReason.REGIME_MISMATCH,
                        details=(
                            "Mean reversion order rejected: "
                            "Al Brooks regime is SPIKE (extreme trend urgency)"
                        ),
                    )

        # 2. Market Tier: Data Quality & Staleness Check
        if market_state.data_quality != DataQualityStatus.PRISTINE:
            return RiskEvaluationResult(
                verdict=RiskDecisionVerdict.REJECT,
                reason=RiskRejectionReason.DATA_QUALITY_DEGRADED,
                details=f"Market data quality is {market_state.data_quality.value}",
            )

        if market_state.freshness_ns > self.config.max_market_staleness_ns:
            return RiskEvaluationResult(
                verdict=RiskDecisionVerdict.REJECT,
                reason=RiskRejectionReason.STALE_MARKET_DATA,
                details=(
                    f"Data freshness {market_state.freshness_ns}ns > "
                    f"tolerance {self.config.max_market_staleness_ns}ns"
                ),
            )

        spread = market_state.best_ask - market_state.best_bid
        mid_price = (market_state.best_bid + market_state.best_ask) / Decimal("2")
        spread_pct = spread / mid_price if mid_price > Decimal("0") else Decimal("1")
        if spread_pct > self.config.max_spread_pct:
            return RiskEvaluationResult(
                verdict=RiskDecisionVerdict.REJECT,
                reason=RiskRejectionReason.SPREAD_TOO_WIDE,
                details=(
                    f"Observed spread {spread_pct:.4%} exceeds limit "
                    f"{self.config.max_spread_pct:.4%}"
                ),
            )

        # 3. Account Tier: Drawdown, Capital Ceiling & Daily Loss Limits
        eval_account = (
            account.with_allocation_ceiling(self.config.capital_allocation_ceiling)
            if self.config.capital_allocation_ceiling is not None
            else account
        )

        if eval_account.current_drawdown_pct >= self.config.max_drawdown_pct:
            self.kill_switch.trigger_escalation(
                target_state=KillSwitchState.EMERGENCY_STOP,
                triggered_by="FORTRESS_ENGINE",
                reason=(
                    f"Hard -10% drawdown limit breached: {eval_account.current_drawdown_pct:.2%}"
                ),
            )
            return RiskEvaluationResult(
                verdict=RiskDecisionVerdict.REJECT,
                reason=RiskRejectionReason.MAX_DRAWDOWN_EXCEEDED,
                details=(
                    f"Current drawdown {eval_account.current_drawdown_pct:.2%} exceeds max "
                    f"{self.config.max_drawdown_pct:.2%}. Triggered EMERGENCY_STOP."
                ),
            )

        if eval_account.daily_loss_pct >= self.config.max_daily_loss_pct:
            return RiskEvaluationResult(
                verdict=RiskDecisionVerdict.REJECT,
                reason=RiskRejectionReason.DAILY_LOSS_EXCEEDED,
                details=(
                    f"Current daily loss {eval_account.daily_loss_pct:.2%} exceeds max "
                    f"{self.config.max_daily_loss_pct:.2%}"
                ),
            )

        # 4. Order Tier: Notional Size & Fat-Finger Price Bands
        effective_price = intent.limit_price if intent.order_type == OrderType.LIMIT else mid_price
        if effective_price is None or effective_price <= Decimal("0"):
            effective_price = mid_price

        order_notional = intent.quantity * effective_price
        if order_notional > self.config.max_order_notional:
            return RiskEvaluationResult(
                verdict=RiskDecisionVerdict.REJECT,
                reason=RiskRejectionReason.MAX_ORDER_SIZE_EXCEEDED,
                details=(
                    f"Order notional {order_notional} exceeds max {self.config.max_order_notional}"
                ),
            )

        if order_notional < self.config.min_order_notional:
            return RiskEvaluationResult(
                verdict=RiskDecisionVerdict.REJECT,
                reason=RiskRejectionReason.MIN_ORDER_SIZE_VIOLATED,
                details=(
                    f"Order notional {order_notional} is below min {self.config.min_order_notional}"
                ),
            )

        if intent.order_type == OrderType.LIMIT and intent.limit_price is not None:
            price_deviation = abs(intent.limit_price - mid_price) / mid_price
            if price_deviation > self.config.fat_finger_band_pct:
                return RiskEvaluationResult(
                    verdict=RiskDecisionVerdict.REJECT,
                    reason=RiskRejectionReason.PRICE_OUTSIDE_BAND,
                    details=(
                        f"Limit price {intent.limit_price} deviates {price_deviation:.2%} "
                        f"from mid-price {mid_price}"
                    ),
                )

        # 5. Position & Exposure Tier: Ceiling & Leverage Checks
        new_gross_exposure = eval_account.gross_exposure + order_notional

        # Check capital allocation ceiling
        if (
            self.config.capital_allocation_ceiling is not None
            and new_gross_exposure > self.config.capital_allocation_ceiling
        ):
            return RiskEvaluationResult(
                verdict=RiskDecisionVerdict.REJECT,
                reason=RiskRejectionReason.CAPITAL_CEILING_EXCEEDED,
                details=(
                    f"New gross exposure {new_gross_exposure} exceeds capital allocation ceiling "
                    f"{self.config.capital_allocation_ceiling}"
                ),
            )

        if new_gross_exposure > self.config.max_gross_exposure:
            return RiskEvaluationResult(
                verdict=RiskDecisionVerdict.REJECT,
                reason=RiskRejectionReason.MAX_EXPOSURE_EXCEEDED,
                details=(
                    f"New gross exposure {new_gross_exposure} exceeds ceiling "
                    f"{self.config.max_gross_exposure}"
                ),
            )

        # Check leverage ratio against authorized equity
        if eval_account.equity > Decimal("0"):
            leverage = new_gross_exposure / eval_account.equity
            if leverage > self.config.max_leverage_ratio:
                return RiskEvaluationResult(
                    verdict=RiskDecisionVerdict.REJECT,
                    reason=RiskRejectionReason.MAX_LEVERAGE_EXCEEDED,
                    details=(
                        f"Projected leverage {leverage:.2f}x exceeds maximum allowed "
                        f"{self.config.max_leverage_ratio:.2f}x"
                    ),
                )

        if order_notional > eval_account.available_margin:
            return RiskEvaluationResult(
                verdict=RiskDecisionVerdict.REJECT,
                reason=RiskRejectionReason.INSUFFICIENT_MARGIN,
                details=(
                    f"Required margin {order_notional} exceeds available "
                    f"{eval_account.available_margin}"
                ),
            )

        # All 5 Tiers Cleared: Stamp ApprovedOrderIntent
        evaluation_id = uuid4()
        approved = ApprovedOrderIntent.stamp(
            intent=intent,
            evaluation_id=evaluation_id,
            policy_version=self.config.policy_version,
        )

        return RiskEvaluationResult(
            verdict=RiskDecisionVerdict.APPROVE,
            approved_intent=approved,
            details="All risk tiers verified and cleared",
        )

    def record_trade_result(
        self,
        instrument_id: str | UUID,
        pnl: Decimal,
        timestamp: datetime | None = None,
    ) -> bool:
        """Update StoplossGuard with closed trade PnL.

        Returns True if cooldown was triggered.
        """
        if pnl < Decimal("0"):
            return self.stoploss_guard.record_loss(instrument_id, timestamp=timestamp)
        self.stoploss_guard.record_win(instrument_id)
        return False

    def record_loss(
        self,
        instrument_id: str | UUID,
        timestamp: datetime | None = None,
    ) -> bool:
        """Directly record a stop-out loss for an instrument."""
        return self.stoploss_guard.record_loss(instrument_id, timestamp=timestamp)

    def record_win(self, instrument_id: str | UUID) -> None:
        """Reset consecutive loss streak for an instrument."""
        self.stoploss_guard.record_win(instrument_id)

    def clear_cooldown(self, instrument_id: str | UUID) -> None:
        """Manually clear StoplossGuard cooldown for an instrument."""
        self.stoploss_guard.clear_cooldown(instrument_id)

    def update_market_returns(
        self,
        returns: Mapping[str, Decimal | float],
    ) -> Decimal:
        """Update FinRL Turbulence Index with multi-asset returns vector."""
        return self.turbulence.record_returns_vector(returns)

    def get_turbulence_evaluation(self) -> TurbulenceEvaluation:
        """Return current multi-asset turbulence metrics snapshot."""
        return self.turbulence.evaluate()
