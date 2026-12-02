"""Unit tests for Telegram and Discord bot /readiness commands (Phase 8)."""

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from quantara.control.auth import AtlasRBACManager, AtlasRole, AtlasUser
from quantara.control.router import AtlasRouter
from quantara.control.store import AtlasOperationsStore
from quantara.factory.strategy_bot import StrategyBotHandler
from scripts.evaluate_money_readiness import GateResult


@pytest.fixture
def mock_gate_results() -> list[GateResult]:
    return [
        GateResult(gate_id="GATE-1", name="Market Data Feed Integrity", passed=True, details="5/5 instruments live"),
        GateResult(gate_id="GATE-2", name="Option B Forward Soak", passed=False, details="0/41 strategies graduated", required_action="Soak for 20+ trades"),
        GateResult(gate_id="GATE-3", name="Prop Challenge Monte Carlo", passed=True, details="Pass probability: 96.2%"),
        GateResult(gate_id="GATE-4", name="Research Node Daemon Freshness", passed=True, details="All daemons active"),
        GateResult(gate_id="GATE-5", name="Database Isolation & Schema Guard", passed=True, details="Dual VPS isolated"),
        GateResult(gate_id="GATE-6", name="Absolute SOL Ban Verification", passed=True, details="Zero SOL references"),
        GateResult(gate_id="GATE-7", name="Architectural Invariants & ADRs", passed=True, details="Pure Decimal, causal bars"),
    ]


@pytest.mark.asyncio
async def test_strategy_bot_readiness_command(mock_gate_results: list[GateResult]) -> None:
    """Verify StrategyBot (@quantara2_bot) responds to /readiness command with formatted gate status."""
    handler = StrategyBotHandler(
        specs_dir=Path("src/quantara/strategies/specs"),
        founder_tg_id="100000000",
        repo_root=Path("."),
    )

    with patch("scripts.evaluate_money_readiness.evaluate_all_gates", return_value=mock_gate_results):
        reply_text, markup = await handler.handle_message(
            sender_id="100000000",
            text="/readiness",
            username="JayFounder",
        )

        assert "Quantara Capital Readiness Assessment" in reply_text
        assert "NOT_READY_FOR_CAPITAL" in reply_text
        assert "6/7 Gates Passed" in reply_text
        assert "GATE-1: Market Data Feed Integrity" in reply_text
        assert "GATE-2: Option B Forward Soak" in reply_text
        assert "❌" in reply_text
        assert "✅" in reply_text


@pytest.mark.asyncio
async def test_admin_bot_readiness_command(mock_gate_results: list[GateResult]) -> None:
    """Verify Atlas Admin Bot (@quantara0_bot) responds to /readiness command via AtlasRouter."""
    rbac = AtlasRBACManager()
    founder_user = AtlasUser(
        user_id=uuid4(),
        telegram_id="100000000",
        username="Founder",
        display_name="Jay (Founder & CIO)",
        role=AtlasRole.SUPER_ADMIN,
    )
    rbac.register_user(founder_user)
    audit = MagicMock()
    store = AtlasOperationsStore()

    router = AtlasRouter(
        rbac=rbac,
        audit_logger=audit,
        store=store,
        environment="VANTAGE_MT5",
    )

    with patch("scripts.evaluate_money_readiness.evaluate_all_gates", return_value=mock_gate_results):
        resp = await router.handle_message(
            telegram_user_id="100000000",
            text="/readiness",
            username="JayFounder",
        )

        assert "Quantara Capital Readiness Assessment" in resp.text
        assert "NOT_READY_FOR_CAPITAL" in resp.text
        assert "6/7 Gates Passed" in resp.text
        assert "GATE-6: Absolute SOL Ban Verification" in resp.text
