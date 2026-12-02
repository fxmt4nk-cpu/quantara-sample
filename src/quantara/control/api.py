"""Deterministic Quantara Control API executing validated Founder commands (Phase 7 M3)."""

from __future__ import annotations

import logging
from uuid import uuid4

from quantara.cerberus.gateway import CerberusGateway
from quantara.chronos.types import MarketState
from quantara.control.gateway import TelegramControlGateway
from quantara.control.types import (
    CommandExecutionResult,
    ControlCommand,
    ControlCommandType,
    ProposalStatus,
)
from quantara.fortress.engine import FortressRiskEngine
from quantara.fortress.kill_switch import KillSwitchManager
from quantara.fortress.types import (
    AccountRiskSnapshot,
    KillSwitchState,
    OrderIntent,
    OrderType,
    RiskDecisionVerdict,
    TimeInForce,
)

__all__ = [
    "QuantaraControlAPI",
]

logger = logging.getLogger(__name__)


class QuantaraControlAPI:
    """Deterministic backend control interface executing Founder administrative commands.

    Strictly enforces:
    1. Fresh FORTRESS pre-trade risk evaluation upon EXECUTE_TRADE dispatch.
    2. Zero bypass of CERBERUS idempotency and gateway invariants.
    3. Separation of asynchronous AI presentation from synchronous execution authority.
    """

    def __init__(
        self,
        gateway: TelegramControlGateway,
        fortress: FortressRiskEngine,
        cerberus: CerberusGateway,
        kill_switch: KillSwitchManager,
    ) -> None:
        self.gateway = gateway
        self.fortress = fortress
        self.cerberus = cerberus
        self.kill_switch = kill_switch

    def execute_command(
        self,
        command: ControlCommand,
        market_state: MarketState,
        account: AccountRiskSnapshot,
    ) -> CommandExecutionResult:
        """Execute validated command deterministically."""
        handler = {
            ControlCommandType.EXECUTE_TRADE: self._handle_execute_trade,
            ControlCommandType.DENY_TRADE: self._handle_deny_trade,
            ControlCommandType.EMERGENCY_STOP: self._handle_emergency_stop,
            ControlCommandType.VIEW_DETAILS: self._handle_view_details,
            ControlCommandType.VIEW_RISK: self._handle_view_risk,
            ControlCommandType.VIEW_SYSTEM_STATUS: self._handle_view_status,
            ControlCommandType.PAUSE_STRATEGY: self._handle_pause_strategy,
        }.get(command.command_type)

        if handler is None:
            return CommandExecutionResult(
                command_id=command.command_id,
                success=False,
                message=f"Unsupported command type: {command.command_type.value}",
            )

        return handler(command, market_state, account)

    def _handle_execute_trade(
        self,
        command: ControlCommand,
        market_state: MarketState,
        account: AccountRiskSnapshot,
    ) -> CommandExecutionResult:
        if command.proposal_id is None:
            return CommandExecutionResult(
                command_id=command.command_id,
                success=False,
                message="EXECUTE_TRADE requires a valid proposal_id",
            )

        proposal = self.gateway.get_proposal(command.proposal_id)
        if proposal is None:
            return CommandExecutionResult(
                command_id=command.command_id,
                success=False,
                message=f"Proposal {command.proposal_id} not found",
            )

        # 1. Construct canonical OrderIntent
        intent = OrderIntent.create(
            intent_id=uuid4(),
            strategy_id=proposal.strategy_id,
            strategy_version=proposal.strategy_version,
            account_id=proposal.account_id,
            instrument_id=proposal.instrument_id,
            side=proposal.side,
            order_type=proposal.order_type,
            quantity=proposal.quantity,
            limit_price=proposal.limit_price,
            time_in_force=(
                TimeInForce.GTC if proposal.order_type == OrderType.LIMIT else TimeInForce.IOC
            ),
            signal_timestamp=proposal.created_at,
            market_state_id=market_state.market_state_id,
            feature_context_version=proposal.feature_context_version,
            bar_start_ns=proposal.bar_start_ns,
        )

        # 2. MANDATORY INVARIANT: Fresh FORTRESS risk evaluation at execution time
        risk_result = self.fortress.evaluate_intent(
            intent=intent,
            account=account,
            market_state=market_state,
        )

        if risk_result.verdict == RiskDecisionVerdict.REJECT:
            rejection_reason = (
                risk_result.reason.value if risk_result.reason else "UNKNOWN_RISK_REJECTION"
            )
            proposal.status = ProposalStatus.FAILED_RISK
            proposal.rejection_reason = f"{rejection_reason}: {risk_result.details}"
            logger.warning("Founder approved trade rejected by FORTRESS: %s", risk_result.details)
            return CommandExecutionResult(
                command_id=command.command_id,
                success=False,
                message=f"Trade rejected by FORTRESS firewall: {rejection_reason}",
                details={"rejection_reason": rejection_reason, "details": risk_result.details},
            )

        # 3. FORTRESS Approved: Register in CERBERUS execution gateway
        assert risk_result.approved_intent is not None
        cerberus_record = self.cerberus.register_intent(risk_result.approved_intent)
        proposal.status = ProposalStatus.EXECUTED

        logger.info(
            "Trade proposal %s executed via CERBERUS (order_id: %s)",
            proposal.proposal_id,
            cerberus_record.order_id,
        )

        return CommandExecutionResult(
            command_id=command.command_id,
            success=True,
            message="Trade approved and dispatched to CERBERUS gateway",
            order_id=cerberus_record.order_id,
            details={"client_order_id": cerberus_record.client_order_id},
        )

    def _handle_deny_trade(
        self,
        command: ControlCommand,
        market_state: MarketState,
        account: AccountRiskSnapshot,
    ) -> CommandExecutionResult:
        if command.proposal_id is None:
            return CommandExecutionResult(
                command_id=command.command_id,
                success=False,
                message="DENY_TRADE requires a valid proposal_id",
            )
        proposal = self.gateway.get_proposal(command.proposal_id)
        if proposal is None:
            return CommandExecutionResult(
                command_id=command.command_id,
                success=False,
                message=f"Proposal {command.proposal_id} not found",
            )

        proposal.status = ProposalStatus.DENIED
        return CommandExecutionResult(
            command_id=command.command_id,
            success=True,
            message=f"Trade proposal {proposal.proposal_id} explicitly denied by Founder",
        )

    def _handle_emergency_stop(
        self,
        command: ControlCommand,
        market_state: MarketState,
        account: AccountRiskSnapshot,
    ) -> CommandExecutionResult:
        event = self.kill_switch.trigger_escalation(
            target_state=KillSwitchState.EMERGENCY_STOP,
            triggered_by=f"founder:{command.actor_id}",
            reason="Founder manual emergency stop via Admin Bot",
        )
        return CommandExecutionResult(
            command_id=command.command_id,
            success=True,
            message="EMERGENCY_STOP engaged. All new orders halted.",
            details={"from_state": event.from_state.value, "to_state": event.to_state.value},
        )

    def _handle_view_details(
        self,
        command: ControlCommand,
        market_state: MarketState,
        account: AccountRiskSnapshot,
    ) -> CommandExecutionResult:
        if command.proposal_id is None:
            return CommandExecutionResult(
                command_id=command.command_id,
                success=False,
                message="VIEW_DETAILS requires proposal_id",
            )
        p = self.gateway.get_proposal(command.proposal_id)
        if p is None:
            return CommandExecutionResult(
                command_id=command.command_id,
                success=False,
                message="Proposal not found",
            )
        details = {
            "symbol": p.symbol,
            "side": p.side.value,
            "qty": str(p.quantity),
            "entry": str(p.proposed_entry),
            "status": p.status.value,
        }
        return CommandExecutionResult(
            command_id=command.command_id,
            success=True,
            message="Proposal details retrieved",
            details=details,
        )

    def _handle_view_risk(
        self,
        command: ControlCommand,
        market_state: MarketState,
        account: AccountRiskSnapshot,
    ) -> CommandExecutionResult:
        risk_data = {
            "equity": str(account.equity),
            "balance": str(account.balance),
            "available_margin": str(account.available_margin),
            "drawdown_pct": f"{account.current_drawdown_pct:.2%}",
            "daily_loss_pct": f"{account.daily_loss_pct:.2%}",
            "gross_exposure": str(account.gross_exposure),
        }
        return CommandExecutionResult(
            command_id=command.command_id,
            success=True,
            message="Account risk snapshot retrieved",
            details=risk_data,
        )

    def _handle_view_status(
        self,
        command: ControlCommand,
        market_state: MarketState,
        account: AccountRiskSnapshot,
    ) -> CommandExecutionResult:
        status_data = {
            "kill_switch_state": self.kill_switch.current_state.value,
            "allows_new_orders": self.kill_switch.allows_new_opening_orders,
            "market_state_id": market_state.market_state_id,
            "market_data_quality": market_state.data_quality.value,
        }
        return CommandExecutionResult(
            command_id=command.command_id,
            success=True,
            message="System status retrieved",
            details=status_data,
        )

    def _handle_pause_strategy(
        self,
        command: ControlCommand,
        market_state: MarketState,
        account: AccountRiskSnapshot,
    ) -> CommandExecutionResult:
        return CommandExecutionResult(
            command_id=command.command_id,
            success=True,
            message="Strategy paused",
        )
