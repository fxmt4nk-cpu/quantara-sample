"""Telegram Control Gateway for Founder HITL command authentication (Phase 7 M3)."""

from __future__ import annotations

import logging
from uuid import UUID, uuid4

from quantara.control.transport import MockTelegramTransport, TelegramTransportProtocol
from quantara.control.types import (
    ControlCommand,
    ControlCommandType,
    ProposalStatus,
    TradeProposal,
)

__all__ = [
    "UnauthorizedFounderError",
    "ProposalExpiredError",
    "ProposalAlreadyProcessedError",
    "TelegramControlGateway",
]

logger = logging.getLogger(__name__)


class UnauthorizedFounderError(PermissionError):
    """Raised when an incoming Telegram command originates from an unauthorized user."""


class ProposalExpiredError(ValueError):
    """Raised when Founder attempts to execute an expired proposal."""


class ProposalAlreadyProcessedError(ValueError):
    """Raised when Founder attempts duplicate action on an already processed proposal."""


class TelegramControlGateway:
    """Security and validation gateway for incoming Founder Telegram updates."""

    def __init__(
        self,
        authorized_founder_id: str,
        transport: TelegramTransportProtocol | None = None,
        admin_chat_id: str = "123456789",
        environment: str = "LIVE",
    ) -> None:
        self.authorized_founder_id = authorized_founder_id
        self.transport = transport or MockTelegramTransport()
        self.admin_chat_id = admin_chat_id
        self.environment = environment
        self._proposals: dict[UUID, TradeProposal] = {}
        self._processed_commands: set[UUID] = set()

    def register_proposal(self, proposal: TradeProposal) -> None:
        """Register newly emitted trade proposal awaiting Founder review."""
        proposal.status = ProposalStatus.PENDING_ACTION
        self._proposals[proposal.proposal_id] = proposal

    def get_proposal(self, proposal_id: UUID) -> TradeProposal | None:
        return self._proposals.get(proposal_id)

    async def broadcast_proposal(self, proposal: TradeProposal) -> bool:
        """Send formatted trade proposal with interactive inline buttons to Founder Admin Bot."""
        self.register_proposal(proposal)

        prefix = "<b>[🧪 PAPER TRADE]</b>\n" if self.environment == "PAPER" else ""
        lines = [
            f"{prefix}<b>🎯 QUANTARA TRADE PROPOSAL</b>",
            "",
            f"<b>Instrument:</b> {proposal.symbol}",
            f"<b>Direction:</b> {proposal.side.value.upper()}",
            f"<b>Type:</b> {proposal.order_type.value.upper()}",
            f"<b>Size:</b> {proposal.quantity}",
            f"<b>Entry Target:</b> {proposal.proposed_entry}",
        ]
        if proposal.stop_loss:
            lines.append(f"<b>Stop Loss:</b> {proposal.stop_loss}")
        if proposal.take_profit:
            lines.append(f"<b>Take Profit:</b> {proposal.take_profit}")
        if proposal.risk_reward_ratio:
            lines.append(f"<b>R:R Ratio:</b> {proposal.risk_reward_ratio}")
        if proposal.ai_summary:
            lines.append(f"\n<b>AI Context:</b> <i>{proposal.ai_summary}</i>")

        lines.append(f"\n<i>Expires: {proposal.expires_at.strftime('%Y-%m-%d %H:%M:%S UTC')}</i>")

        buttons = {
            "inline_keyboard": [
                [
                    {
                        "text": "✅ EXECUTE",
                        "callback_data": f"cmd:execute_trade:{proposal.proposal_id}",
                    },
                    {
                        "text": "❌ DENY",
                        "callback_data": f"cmd:deny_trade:{proposal.proposal_id}",
                    },
                ],
                [
                    {
                        "text": "📊 DETAILS",
                        "callback_data": f"cmd:view_details:{proposal.proposal_id}",
                    },
                    {
                        "text": "🛡️ RISK",
                        "callback_data": f"cmd:view_risk:{proposal.proposal_id}",
                    },
                ],
            ]
        }

        try:
            await self.transport.send_message(
                chat_id=self.admin_chat_id,
                text="\n".join(lines),
                reply_markup=buttons,
            )
            return True
        except Exception as err:
            logger.error("Failed to broadcast proposal to Admin Bot: %s", err)
            return False

    def parse_callback(
        self,
        sender_id: str,
        callback_data: str,
    ) -> ControlCommand:
        """Authenticate Founder callback and return validated ControlCommand.

        Enforces:
        1. Strict identity check against authorized_founder_id.
        2. Proposal presence & status check.
        3. Proposal expiry check.
        4. Replay and duplicate submission protection.
        """
        # 1. Identity Check
        if str(sender_id) != str(self.authorized_founder_id):
            raise UnauthorizedFounderError(
                f"Unauthorized user {sender_id} denied access to Admin Bot"
            )

        # Expected callback format: 'cmd:<command_type>:<optional_proposal_id>'
        parts = callback_data.split(":")
        if len(parts) < 2 or parts[0] != "cmd":
            raise ValueError(f"Malformed callback data: {callback_data}")

        cmd_type_str = parts[1]
        try:
            cmd_type = ControlCommandType(cmd_type_str)
        except ValueError as err:
            raise ValueError(f"Unknown command type: {cmd_type_str}") from err

        proposal_id: UUID | None = None
        if len(parts) >= 3 and parts[2]:
            proposal_id = UUID(parts[2])

        # 2. Proposal Validation (if targeted at a proposal)
        if proposal_id is not None:
            proposal = self._proposals.get(proposal_id)
            if proposal is None:
                raise ValueError(f"Proposal {proposal_id} not found")

            # 3. Expiry Check
            if proposal.is_expired:
                proposal.status = ProposalStatus.EXPIRED
                raise ProposalExpiredError(f"Proposal {proposal_id} has expired")

            # 4. Replay Check
            if proposal.status not in (ProposalStatus.PENDING_ACTION, ProposalStatus.CREATED):
                raise ProposalAlreadyProcessedError(
                    f"Proposal {proposal_id} already processed (state: {proposal.status.value})"
                )

        command_id = uuid4()
        return ControlCommand(
            command_id=command_id,
            command_type=cmd_type,
            actor_id=str(sender_id),
            proposal_id=proposal_id,
        )
