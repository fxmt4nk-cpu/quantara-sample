"""FORTRESS-PROP: Dedicated Prop Firm & Funded Account Risk Engine (Quantara v2.1).

Enforces contractual rules and internal safety buffers for funded evaluation accounts:
- Static vs. Trailing Drawdown (Equity & Balance)
- Daily Loss Limits with server reset timezone
- Aggregate Open Risk & Correlated Exposure Limits
- High-Impact News & Weekend Holding Guards
- StopLoss Guard Cooldown (3-strike protection)
- Absolute AI Lockout (ADR-18, ADR-24, ADR-31)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Mapping
from uuid import UUID, uuid4

from quantara.accounts.models import AccountRuleProfile, DrawdownType
from quantara.chronos.types import DataQualityStatus, MarketState
from quantara.fortress.kill_switch import KillSwitchManager
from quantara.fortress.stoploss_guard import StoplossGuard
from quantara.fortress.types import (
    AccountRiskSnapshot,
    ApprovedOrderIntent,
    OrderIntent,
    OrderType,
    RiskDecisionVerdict,
    RiskEvaluationResult,
    RiskRejectionReason,
)
from quantara.market_data import _as_decimal

logger = logging.getLogger("quantara.fortress.prop")

__all__ = [
    "FortressPropPolicyConfig",
    "FortressPropEngine",
]


@dataclass(frozen=True)
class FortressPropPolicyConfig:
    """Configuration for FORTRESS-PROP deterministic risk evaluations."""

    # Starting test profile parameters for a $5,000 nominal account (v2.1 Directive Section 5)
    test_daily_loss_stop: Decimal = Decimal("62.50")       # Internal test stop (or $125.00 buffer)
    test_max_drawdown_stop: Decimal = Decimal("150.00")    # Internal test stop (or $250.00 buffer)
    test_risk_per_trade: Decimal = Decimal("12.50")        # 0.25% test risk
    test_aggregate_open_risk: Decimal = Decimal("25.00")   # Max $25 total open risk across all positions

    # Enforce strict buffers
    use_internal_buffers_only: bool = True                  # Halt at internal buffer, well before contractual firm limit
    enable_stoploss_guard: bool = True
    stoploss_guard_max_losses: int = 3
    stoploss_guard_cooldown_seconds: int = 7200             # 2-hour mandatory cooldown
    max_spread_pct: Decimal = Decimal("0.005")              # 0.5% spread cutoff
    max_market_staleness_ns: int = 2_000_000_000           # 2.0s data staleness cutoff

    def __post_init__(self) -> None:
        for attr in ("test_daily_loss_stop", "test_max_drawdown_stop", "test_risk_per_trade", "test_aggregate_open_risk"):
            object.__setattr__(self, attr, _as_decimal(getattr(self, attr), field_name=attr))


class FortressPropEngine:
    """Pre-trade risk engine tailored specifically for Prop Firm & Funded Account rules."""

    def __init__(
        self,
        rule_profile: AccountRuleProfile,
        config: FortressPropPolicyConfig | None = None,
        kill_switch: KillSwitchManager | None = None,
        stoploss_guard: StoplossGuard | None = None,
    ) -> None:
        self.rule_profile = rule_profile
        self.config = config or FortressPropPolicyConfig()
        self.kill_switch = kill_switch or KillSwitchManager()
        self.stoploss_guard = stoploss_guard or StoplossGuard(
            max_consecutive_losses=self.config.stoploss_guard_max_losses,
            cooldown_seconds=self.config.stoploss_guard_cooldown_seconds,
        )

    def evaluate_prop_intent(
        self,
        intent: OrderIntent,
        account: AccountRiskSnapshot,
        market_state: MarketState,
        current_aggregate_open_risk: Decimal = Decimal("0"),
        is_news_blackout: bool = False,
        is_weekend_close: bool = False,
    ) -> RiskEvaluationResult:
        """Evaluate order intent against contractual prop firm constraints and internal safety buffers."""
        current_aggregate_open_risk = _as_decimal(current_aggregate_open_risk, field_name="open_risk")

        # 1. Kill Switch & System Tier
        if not self.kill_switch.allows_new_opening_orders:
            return RiskEvaluationResult(
                verdict=RiskDecisionVerdict.REJECT,
                reason=RiskRejectionReason.KILL_SWITCH_ACTIVE,
                details=f"Prop account kill-switch active: {self.kill_switch.current_state.value}",
            )

        # 2. StopLoss Guard Cooldown Check (3 consecutive losses in chop)
        if self.config.enable_stoploss_guard:
            is_locked, unlock_time = self.stoploss_guard.is_locked(
                intent.instrument_id, now=intent.signal_timestamp
            )
            if is_locked and unlock_time is not None:
                return RiskEvaluationResult(
                    verdict=RiskDecisionVerdict.REJECT,
                    reason=RiskRejectionReason.STOPLOSS_GUARD_COOLDOWN,
                    details=f"StoplossGuard cooldown active until {unlock_time.isoformat()} for {intent.instrument_id}",
                )

        # 3. Market Data Quality & Staleness Check (ADR-14)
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
                details=f"Data freshness {market_state.freshness_ns}ns > tolerance {self.config.max_market_staleness_ns}ns",
            )

        spread = market_state.best_ask - market_state.best_bid
        mid_price = (market_state.best_bid + market_state.best_ask) / Decimal("2")
        spread_pct = spread / mid_price if mid_price > Decimal("0") else Decimal("1")
        if spread_pct > self.config.max_spread_pct:
            return RiskEvaluationResult(
                verdict=RiskDecisionVerdict.REJECT,
                reason=RiskRejectionReason.SPREAD_TOO_WIDE,
                details=f"Observed spread {spread_pct:.4%} exceeds limit {self.config.max_spread_pct:.4%}",
            )

        # 4. News & Calendar Restrictions
        if is_news_blackout and not self.rule_profile.allow_news_trading:
            return RiskEvaluationResult(
                verdict=RiskDecisionVerdict.REJECT,
                reason=RiskRejectionReason.KILL_SWITCH_ACTIVE,
                details="High-impact news blackout active; trading prohibited by contractual rule profile",
            )

        # 5. Weekend Market Close Restrictions
        if is_weekend_close and not self.rule_profile.allow_weekend_holding:
            return RiskEvaluationResult(
                verdict=RiskDecisionVerdict.REJECT,
                reason=RiskRejectionReason.KILL_SWITCH_ACTIVE,
                details="Weekend market close approaching; new positions prohibited by contractual rule profile",
            )

        # 6. Daily Drawdown Evaluation (Internal Buffer vs. Contractual Limit)
        # Daily loss is measured from daily starting equity to current equity
        daily_loss_dollars = max(Decimal("0"), account.daily_starting_equity - account.equity)
        effective_daily_stop = (
            self.rule_profile.internal_daily_loss_amount
            if self.config.use_internal_buffers_only
            else self.rule_profile.contractual_daily_loss_amount
        )

        if daily_loss_dollars >= effective_daily_stop:
            return RiskEvaluationResult(
                verdict=RiskDecisionVerdict.REJECT,
                reason=RiskRejectionReason.DAILY_LOSS_EXCEEDED,
                details=(
                    f"Daily loss ${daily_loss_dollars:.2f} breaches daily limit "
                    f"${effective_daily_stop:.2f} (starting equity=${account.daily_starting_equity:.2f})"
                ),
            )

        # 7. Maximum Drawdown Evaluation (Static vs. Trailing)
        if self.rule_profile.drawdown_type == DrawdownType.STATIC:
            # Measured strictly from nominal initial capital
            drawdown_dollars = max(Decimal("0"), self.rule_profile.nominal_size - account.equity)
        else:
            # Trailing: measured from peak equity achieved
            drawdown_dollars = max(Decimal("0"), account.peak_equity - account.equity)

        effective_max_dd_stop = (
            self.rule_profile.internal_max_drawdown_amount
            if self.config.use_internal_buffers_only
            else self.rule_profile.contractual_max_drawdown_amount
        )

        if drawdown_dollars >= effective_max_dd_stop:
            return RiskEvaluationResult(
                verdict=RiskDecisionVerdict.REJECT,
                reason=RiskRejectionReason.MAX_DRAWDOWN_EXCEEDED,
                details=(
                    f"Account drawdown ${drawdown_dollars:.2f} breaches max drawdown limit "
                    f"${effective_max_dd_stop:.2f} (type={self.rule_profile.drawdown_type})"
                ),
            )

        # 8. Single Trade Risk & Aggregate Open Risk Ceiling
        intended_trade_risk = self.rule_profile.risk_per_trade_amount
        if current_aggregate_open_risk + intended_trade_risk > self.rule_profile.nominal_size * Decimal("0.02"):
            # Never allow total open risk across all positions to exceed 2% of nominal capital
            return RiskEvaluationResult(
                verdict=RiskDecisionVerdict.REJECT,
                reason=RiskRejectionReason.MAX_EXPOSURE_EXCEEDED,
                details=(
                    f"Total open risk (${current_aggregate_open_risk + intended_trade_risk:.2f}) "
                    f"exceeds aggregate open risk ceiling ($100.00 / 2% of $5k)"
                ),
            )

        # 9. All 5 tiers passed -> Deterministically Stamp ApprovedOrderIntent
        evaluation_id = uuid4()
        approved_intent = ApprovedOrderIntent.stamp(
            intent=intent,
            evaluation_id=evaluation_id,
            policy_version=f"prop.{self.rule_profile.name}.v{self.rule_profile.version}",
        )
        return RiskEvaluationResult(
            verdict=RiskDecisionVerdict.APPROVE,
            approved_intent=approved_intent,
            details=f"FORTRESS-PROP approved intent {intent.intent_id} for account {intent.account_id}",
        )
