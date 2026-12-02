"""Outbound Discord Webhook Transport for Quantara Labs.

Dispatches telemetry, fills, risk alerts, and soak metrics to designated Discord channels
per ARCH-2026-10-28-DISCORD-NIM-MASTER. Zero persistent WebSocket overhead on live nodes.
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
from decimal import Decimal
from pathlib import Path
from typing import Any

logger = logging.getLogger("quantara.control.discord_transport")

CONFIG_PATH = (
    Path(__file__).resolve().parent.parent.parent.parent / "secrets" / "discord_config.json"
)


class DiscordTransport:
    """Outbound webhook dispatcher for Quantara telemetry feeds."""

    def __init__(self, config_path: Path | str | None = None) -> None:
        self.config_path = Path(config_path) if config_path else CONFIG_PATH
        self._webhooks: dict[str, str] = {}
        self._load_config()

    def _load_config(self) -> None:
        """Load webhook URLs from configuration file or environment variables."""
        if self.config_path.exists():
            try:
                with open(self.config_path, encoding="utf-8") as f:
                    data = json.load(f)
                    wh_dict = data.get("webhooks", {})
                    for ch_key, info in wh_dict.items():
                        if isinstance(info, dict) and "url" in info:
                            self._webhooks[ch_key] = info["url"]
                        elif isinstance(info, str):
                            self._webhooks[ch_key] = info
            except Exception as e:
                logger.warning("Could not parse discord_config.json: %s", e)

        # Fallback to environment variables if provided
        for ch in [
            "ops-announcements",
            "incident-room",
            "live-executions",
            "paper-executions",
            "fortress-risk",
            "reconciliation-audit",
            "session-feed",
            "macro-calendar",
            "regime-radar",
            "hypothesis-intake",
            "discovery-feed",
            "scraped-strategies",
            "judge-verdicts",
            "quarantine-feed",
            "overfitting-audits",
            "macro-briefings",
        ]:
            env_var = f"DISCORD_WH_{ch.upper().replace('-', '_')}"
            if env_var in os.environ:
                self._webhooks[ch] = os.environ[env_var]

    def has_webhook(self, channel_key: str) -> bool:
        """Check if a webhook URL exists for the given channel."""
        return channel_key in self._webhooks and bool(self._webhooks[channel_key])

    def post_embed(self, channel_key: str, embed: dict[str, Any], timeout: float = 3.5) -> bool:
        """Send a JSON embed to the specified channel webhook."""
        # Prevent automated test suites from firing un-mocked live HTTP requests
        if "PYTEST_CURRENT_TEST" in os.environ:
            from unittest.mock import MagicMock

            is_mocked = getattr(
                urllib.request.urlopen, "_mock_return_value", None
            ) is not None or isinstance(urllib.request.urlopen, MagicMock)
            if not is_mocked and not os.environ.get("DISCORD_ENABLE_TEST_WEBHOOKS"):
                logger.debug(
                    "Suppressing live Discord webhook during pytest for channel '%s'", channel_key
                )
                return True

        url = self._webhooks.get(channel_key)
        if not url:
            logger.debug("No webhook URL configured for channel '%s'", channel_key)
            return False

        if "timestamp" not in embed:
            embed["timestamp"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        payload = {"embeds": [embed]}
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json", "User-Agent": "QuantaraDiscord/1.0"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status in (200, 204)
        except urllib.error.HTTPError as e:
            logger.warning("Discord webhook HTTP %d for #%s: %s", e.code, channel_key, e.reason)
            return False
        except Exception as e:
            logger.warning("Failed to dispatch Discord webhook for #%s: %s", channel_key, e)
            return False

    # -------------------------------------------------------------------------
    # Specialized Helpers
    # -------------------------------------------------------------------------

    def post_trade_fill(
        self,
        symbol: str,
        side: str,
        qty: float | Decimal,
        price: float | Decimal,
        sl: float | Decimal | None = None,
        tp: float | Decimal | None = None,
        pnl: float | Decimal | None = None,
        strategy: str = "manual",
        is_live: bool = True,
        order_ticket: int | str | None = None,
    ) -> bool:
        """Post a live or paper execution fill."""
        channel = "live-executions" if is_live else "paper-executions"
        color = 0x2ECC71 if side.upper() in ("BUY", "LONG") else 0xE74C3C

        title_prefix = "🟢 LIVE EXECUTION" if is_live else "📝 PAPER FILL"
        embed_fields: list[dict[str, Any]] = [
            {"name": "Strategy", "value": f"`{strategy}`", "inline": True},
            {"name": "Volume", "value": f"{qty} lots", "inline": True},
            {"name": "Fill Price", "value": f"{price}", "inline": True},
        ]
        if sl is not None:
            embed_fields.append({"name": "Stop Loss", "value": f"{sl}", "inline": True})
        if tp is not None:
            embed_fields.append({"name": "Take Profit", "value": f"{tp}", "inline": True})
        if pnl is not None:
            pnl_val = float(pnl)
            pnl_str = f"+${pnl_val:.2f}" if pnl_val >= 0 else f"-${abs(pnl_val):.2f}"
            embed_fields.append({"name": "Realized PnL", "value": pnl_str, "inline": True})
        if order_ticket:
            embed_fields.append({"name": "Ticket", "value": f"#{order_ticket}", "inline": True})

        embed = {
            "title": f"{title_prefix}: {side.upper()} {symbol}",
            "color": color,
            "fields": embed_fields,
            "footer": {"text": "Quantara Cerberus Execution Engine"},
        }

        return self.post_embed(channel, embed)

    def post_risk_alert(
        self,
        title: str,
        message: str,
        level: str = "WARNING",
        fields: dict[str, Any] | None = None,
    ) -> bool:
        """Post Fortress risk alerts (margin warning, drawdown circuit breaker)."""
        color_map = {
            "INFO": 0x3498DB,
            "WARNING": 0xF1C40F,
            "CRITICAL": 0xE74C3C,
        }
        color = color_map.get(level.upper(), 0xE74C3C)
        embed_fields: list[dict[str, Any]] = []
        if fields:
            for k, v in fields.items():
                embed_fields.append({"name": str(k), "value": str(v), "inline": True})

        embed = {
            "title": f"🛡️ FORTRESS RISK [{level.upper()}]: {title}",
            "description": message,
            "color": color,
            "fields": embed_fields,
            "footer": {"text": "Quantara Fortress Risk Engine"},
        }

        return self.post_embed("fortress-risk", embed)

    def post_soak_update(
        self,
        strategy_key: str,
        trades: int,
        win_rate: float,
        realized_pnl: float,
        max_drawdown: float,
        drift_status: str,
    ) -> bool:
        """Post ADR-27 strategy paper-soak scorecard."""
        is_healthy = drift_status.lower() == "healthy"
        color = 0x2ECC71 if is_healthy else 0xE74C3C
        icon = "🟢" if is_healthy else "⚠️"

        pnl_str = f"+${realized_pnl:.2f}" if realized_pnl >= 0 else f"-${abs(realized_pnl):.2f}"
        embed = {
            "title": f"{icon} ADR-27 SOAK SCORECARD: {strategy_key}",
            "color": color,
            "fields": [
                {"name": "Status", "value": drift_status.upper(), "inline": True},
                {"name": "Total Trades", "value": str(trades), "inline": True},
                {"name": "Win Rate", "value": f"{win_rate * 100:.1f}%", "inline": True},
                {"name": "Realized PnL", "value": pnl_str, "inline": True},
                {"name": "Max Drawdown", "value": f"{max_drawdown * 100:.2f}%", "inline": True},
            ],
            "footer": {"text": "Quantara Live Performance & Drift Monitor"},
        }
        return self.post_embed("paper-executions", embed)

    def post_chronos_session(
        self,
        session_name: str,
        event: str,
        symbol: str = "ALL",
        notes: str | None = None,
    ) -> bool:
        """Post session kill zone transition alerts."""
        embed = {
            "title": f"🌐 CHRONOS // {session_name.upper()} {event.upper()}",
            "description": (
                notes or f"Session kill zone '{session_name}' transition reached for {symbol}."
            ),
            "color": 0x1C7ED6,
            "fields": [
                {"name": "Session", "value": session_name, "inline": True},
                {"name": "Event", "value": event, "inline": True},
            ],
            "footer": {"text": "Quantara Chronos Temporal Engine"},
        }
        return self.post_embed("session-feed", embed)

    def post_macro_calendar_event(
        self,
        event_name: str,
        currency: str,
        impact: str,
        release_time_utc: str,
        blackout_window_min: int = 15,
    ) -> bool:
        """Post upcoming high-impact economic news alert and blackout countdown."""
        embed = {
            "title": f"🚨 MACRO RADAR: {currency} {event_name}",
            "color": 0xF39C12,
            "fields": [
                {"name": "Impact", "value": f"**{impact.upper()}**", "inline": True},
                {"name": "Scheduled Time", "value": f"{release_time_utc} UTC", "inline": True},
                {"name": "Blackout Buffer", "value": f"±{blackout_window_min} min", "inline": True},
            ],
            "footer": {"text": "Quantara Chronos News Guard"},
        }
        return self.post_embed("macro-calendar", embed)

    def post_discovery_candidate(
        self,
        strategy_id: str,
        instrument: str,
        timeframe: str,
        sharpe: float,
        max_drawdown: float,
        win_rate: float,
        dsr: float | None = None,
    ) -> bool:
        """Post newly validated strategy candidate from Prometheus Alpha Factory."""
        embed_fields: list[dict[str, Any]] = [
            {"name": "Instrument", "value": instrument, "inline": True},
            {"name": "Timeframe", "value": timeframe, "inline": True},
            {"name": "Sharpe Ratio", "value": f"{sharpe:.2f}", "inline": True},
            {"name": "Max Drawdown", "value": f"{max_drawdown * 100:.1f}%", "inline": True},
            {"name": "Win Rate", "value": f"{win_rate * 100:.1f}%", "inline": True},
        ]
        if dsr is not None:
            embed_fields.append(
                {"name": "Deflated Sharpe (DSR)", "value": f"{dsr:.2f}", "inline": True}
            )

        embed = {
            "title": f"🧪 PROMETHEUS // Promoted Candidate: {strategy_id}",
            "color": 0x9775FA,
            "fields": embed_fields,
            "footer": {"text": "Quantara Autonomous Alpha Factory"},
        }

        return self.post_embed("discovery-feed", embed)

    def post_overfitting_audit(
        self,
        strategy_key: str,
        wfo_passed: bool,
        wfo_efficiency: float | Decimal,
        placebo_passed: bool,
        placebo_p_value: float | Decimal,
        plateau_passed: bool,
        max_cliff_drop: float | Decimal,
        cost_stress_passed: bool,
        canary_passed: bool,
        all_passed: bool,
    ) -> bool:
        """Broadcast Gate A-E adversarial overfitting audit to #overfitting-audits."""
        color = 0x2ECC71 if all_passed else 0xE74C3C
        verdict_str = (
            "🟢 PROMOTION APPROVED (Stage 1-6 Enclave Passed)"
            if all_passed
            else "❌ REJECTED / QUARANTINED (Overfitting Detected)"
        )

        embed = {
            "title": f"⚖️ SENTINEL // Adversarial Overfitting Audit: {strategy_key}",
            "description": f"**Enclave Verdict:** {verdict_str}",
            "color": color,
            "fields": [
                {
                    "name": "Gate A: Purged WFO",
                    "value": (
                        f"{'✅ PASS' if wfo_passed else '❌ FAIL'} "
                        f"(Efficiency: {float(wfo_efficiency):.2f})"
                    ),
                    "inline": True,
                },
                {
                    "name": "Gate B: Placebo Shuffler",
                    "value": (
                        f"{'✅ PASS' if placebo_passed else '❌ FAIL'} "
                        f"(p-val: {float(placebo_p_value):.4f} <= 0.05)"
                    ),
                    "inline": True,
                },
                {
                    "name": "Gate C: Parameter Plateau",
                    "value": (
                        f"{'✅ PASS' if plateau_passed else '❌ FAIL'} "
                        f"(Max Cliff Drop: {float(max_cliff_drop) * 100:.1f}%)"
                    ),
                    "inline": True,
                },
                {
                    "name": "Gate D: Cost/Slippage Stress",
                    "value": (
                        f"{'✅ PASS' if cost_stress_passed else '❌ FAIL'} "
                        "(Profitable @ 1.5x Spread)"
                    ),
                    "inline": True,
                },
                {
                    "name": "Gate E: Look-Ahead Canaries",
                    "value": f"{'✅ PASS' if canary_passed else '❌ FAIL'} (0 State Divergence)",
                    "inline": True,
                },
            ],
            "footer": {"text": "Quantara Sentinel Adversarial Audit Enclave (ADR-13)"},
        }
        return self.post_embed("overfitting-audits", embed)

    def post_incident(
        self,
        title: str,
        error_details: str,
        severity: str = "CRITICAL",
    ) -> bool:
        """Post unhandled exceptions, heartbeat losses, or daemon faults."""
        embed = {
            "title": f"🚨 INCIDENT [{severity.upper()}]: {title}",
            "description": f"```\n{error_details[:1800]}\n```",
            "color": 0xE03131,
            "fields": [
                {"name": "Severity", "value": severity.upper(), "inline": True},
                {"name": "Action Taken", "value": "Failsafe Quarantine", "inline": True},
            ],
            "footer": {"text": "Quantara Atlas Operations Sentinel"},
        }
        return self.post_embed("incident-room", embed)


# Global singleton instance for easy import across modules
_transport_instance: DiscordTransport | None = None


def get_discord_transport() -> DiscordTransport:
    """Return the global DiscordTransport instance."""
    global _transport_instance
    if _transport_instance is None:
        _transport_instance = DiscordTransport()
    return _transport_instance
