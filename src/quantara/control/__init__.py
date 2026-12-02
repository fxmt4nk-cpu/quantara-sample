"""Quantara Control Gateway, Status Bot, and Atlas Operations Console (Phase 7)."""

from __future__ import annotations

from quantara.control.alerts import TelegramStatusBot, TelegramStatusBotConfig
from quantara.control.api import QuantaraControlAPI
from quantara.control.atlas_bot import AtlasBot
from quantara.control.audit import AtlasAuditLogger, AuditEntry
from quantara.control.auth import (
    AtlasRBACManager,
    AtlasRole,
    AtlasUser,
    PermissionAction,
    PermissionResult,
)
from quantara.control.gateway import (
    ProposalAlreadyProcessedError,
    ProposalExpiredError,
    TelegramControlGateway,
    UnauthorizedFounderError,
)
from quantara.control.router import AtlasRouter, RouterResponse
from quantara.control.store import (
    AccountProfile,
    AlertRecord,
    AtlasOperationsStore,
    PerformanceData,
    PositionRecord,
    RiskOverviewData,
    TradeRequestRecord,
    TraderProfile,
)
from quantara.control.transport import (
    MockTelegramTransport,
    SentTelegramMessage,
    TelegramTransportProtocol,
)
from quantara.control.types import (
    AlertSeverity,
    CommandExecutionResult,
    ControlCommand,
    ControlCommandType,
    ProposalStatus,
    TelegramAlert,
    TradeProposal,
)
from quantara.control.views import AtlasViewFormatter

__all__ = [
    "AccountProfile",
    "AlertRecord",
    "AlertSeverity",
    "AtlasAuditLogger",
    "AtlasBot",
    "AtlasOperationsStore",
    "AtlasRBACManager",
    "AtlasRole",
    "AtlasRouter",
    "AtlasUser",
    "AtlasViewFormatter",
    "AuditEntry",
    "CommandExecutionResult",
    "ControlCommand",
    "ControlCommandType",
    "MockTelegramTransport",
    "PerformanceData",
    "PermissionAction",
    "PermissionResult",
    "PositionRecord",
    "ProposalAlreadyProcessedError",
    "ProposalExpiredError",
    "ProposalStatus",
    "QuantaraControlAPI",
    "RiskOverviewData",
    "RouterResponse",
    "SentTelegramMessage",
    "TelegramAlert",
    "TelegramControlGateway",
    "TelegramStatusBot",
    "TelegramStatusBotConfig",
    "TelegramTransportProtocol",
    "TradeProposal",
    "TradeRequestRecord",
    "TraderProfile",
    "UnauthorizedFounderError",
]
