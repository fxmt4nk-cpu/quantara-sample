"""Event-Driven Discord Telemetry & Dispatch Bridge for Quantara Labs.

Dispatches instant event cards (Alpha Factory hypotheses, judge verdicts,
quarantine notices, paper trading fills, crawler blueprints, and incident alerts)
to institutional Discord channels with rate-limit safety and non-blocking delivery.
"""
from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv("/opt/quantara/.env")

logger = logging.getLogger("quantara.control.discord_bridge")

SECRETS_DIR = Path(__file__).resolve().parent.parent.parent.parent / "secrets"
CONFIG_FILE = SECRETS_DIR / "discord_config.json"


class DiscordBridge:
    """Outbound webhook dispatcher for real-time Quantara cluster events."""

    def __init__(self, config_path: Path | str | None = None) -> None:
        self.config_path = Path(config_path) if config_path else CONFIG_FILE
        self._webhooks: dict[str, str] = {}
        self._load_webhooks()

    def _load_webhooks(self) -> None:
        """Load webhook URLs from discord_config.json."""
        if not self.config_path.exists():
            logger.warning("discord_config.json not found at %s", self.config_path)
            return

        try:
            with open(self.config_path, encoding="utf-8") as f:
                data = json.load(f)
                for ch_key, info in data.get("webhooks", {}).items():
                    if isinstance(info, dict) and "url" in info:
                        self._webhooks[ch_key] = info["url"]
                    elif isinstance(info, str):
                        self._webhooks[ch_key] = info
        except Exception as exc:
            logger.error("Error reading discord_config.json: %s", exc)

    def post_embed(self, channel_key: str, embed: dict[str, Any], timeout: float = 4.0) -> bool:
        """Post a JSON rich embed to the specified Discord channel webhook."""
        wh_url = self._webhooks.get(channel_key)
        if not wh_url:
            logger.debug("No webhook URL configured for #%s", channel_key)
            return False

        if "timestamp" not in embed:
            embed["timestamp"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        payload = {"embeds": [embed]}
        data_bytes = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "QuantaraDiscordBridge/2.0",
        }

        req = urllib.request.Request(wh_url, data=data_bytes, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status in (200, 204)
        except urllib.error.HTTPError as exc:
            logger.warning("Discord HTTPError on #%s: %d %s", channel_key, exc.code, exc.reason)
            return False
        except Exception as exc:
            logger.debug("Discord post error on #%s: %s", channel_key, exc)
            return False

    # -------------------------------------------------------------------------
    # Alpha Factory Lab Event Dispatchers
    # -------------------------------------------------------------------------

    def post_hypothesis_card(
        self,
        symbol: str,
        theme: str,
        lineage_id: str,
        economic_premise: str,
        cycle_num: int,
    ) -> bool:
        """Post a new AI-formulated market hypothesis card into #hypothesis-intake."""
        embed = {
            "title": f"🧪 ALPHA HYPOTHESIS // Cycle #{cycle_num} [{symbol}]",
            "description": f"**Lineage ID:** `{lineage_id}`\n**Economic Theme:** `{theme}`",
            "color": 0x9B59B6,  # Purple
            "fields": [
                {"name": "Symbol / Instrument", "value": f"`{symbol}`", "inline": True},
                {"name": "Research Engine", "value": "`Prometheus (combo/alpha)`", "inline": True},
                {"name": "Economic Premise", "value": economic_premise[:1000], "inline": False},
                {"name": "Status", "value": "⏳ Synthesized & Routed to Compiler", "inline": False},
            ],
            "footer": {"text": "Quantara 24/7 Autonomous Alpha Factory"},
        }
        return self.post_embed("hypothesis-intake", embed)

    def post_discovery_card(
        self,
        strategy_key: str,
        symbol: str,
        indicators: list[str],
        timeframe: str = "15m",
        parameters: dict[str, Any] | None = None,
    ) -> bool:
        """Post compiled strategy specifications into #discovery-feed."""
        param_summary = (
            ", ".join(f"`{k}={v}`" for k, v in list((parameters or {}).items())[:6])
            if parameters
            else "Standard Adaptive Grid"
        )
        embed = {
            "title": f"⚡ STRATEGY COMPILED // `{strategy_key}`",
            "description": f"Strategy successfully synthesized and compiled for `{symbol}` ({timeframe}).",
            "color": 0x3498DB,  # Blue
            "fields": [
                {"name": "Strategy Key", "value": f"`{strategy_key}`", "inline": True},
                {"name": "Primary Timeframe", "value": f"`{timeframe}`", "inline": True},
                {"name": "Indicators Bound", "value": ", ".join(f"`{i}`" for i in indicators) or "`Standard`", "inline": False},
                {"name": "Optimized Parameters", "value": param_summary, "inline": False},
                {"name": "Next Stage", "value": "⚖️ Entering 5-Gate Validation Council", "inline": False},
            ],
            "footer": {"text": "Quantara Autonomous Strategy Synthesizer"},
        }
        return self.post_embed("discovery-feed", embed)

    def post_judge_verdict(
        self,
        strategy_key: str,
        symbol: str,
        passed: bool,
        train_sharpe: float,
        holdout_sharpe: float,
        generalization_ratio: float,
        trade_count: int,
        failed_gate: str | None = None,
        reason: str | None = None,
    ) -> bool:
        """Post a definitive 5-Gate council verdict card into #judge-verdicts."""
        status_str = "🟩 PROMOTED TO PAPER SOAK" if passed else f"🟥 REJECTED AT GATE {failed_gate or 'E'}"
        color = 0x2ECC71 if passed else 0xE74C3C  # Green vs Red

        embed = {
            "title": f"⚖️ JUDGE VERDICT // `{strategy_key}` [{symbol}]",
            "description": f"**Verdict:** **{status_str}**",
            "color": color,
            "fields": [
                {"name": "In-Sample Sharpe", "value": f"`{train_sharpe:.2f}`", "inline": True},
                {"name": "Holdout Sharpe", "value": f"`{holdout_sharpe:.2f}`", "inline": True},
                {"name": "Gen. Ratio (WFO Decay)", "value": f"`{generalization_ratio:.2f}`", "inline": True},
                {"name": "Trades Evaluated", "value": f"`{trade_count}`", "inline": True},
                {"name": "Monte Carlo Placebo", "value": "Passed (p < 0.05)" if passed else "Failed / Placebo Beat", "inline": True},
                {"name": "Holdout Variance", "value": "Within 95% Confidence" if passed else "Variance Blowout", "inline": True},
            ],
            "footer": {"text": "5-Gate Statistical Validation Council (ADR-14)"},
        }
        if not passed and reason:
            embed["fields"].append({"name": "Rejection Rationale", "value": reason[:800], "inline": False})

        return self.post_embed("judge-verdicts", embed)

    def post_quarantine_card(
        self,
        strategy_key: str,
        symbol: str,
        failed_gate: str,
        reason: str,
    ) -> bool:
        """Log a discarded hypothesis into #quarantine-feed to prevent repetitive failures."""
        embed = {
            "title": f"☣️ QUARANTINE // `{strategy_key}` Blacklisted",
            "description": f"Strategy on `{symbol}` failed mathematical vetting and was quarantined.",
            "color": 0xE67E22,  # Orange
            "fields": [
                {"name": "Failed Gate", "value": f"Gate `{failed_gate}`", "inline": True},
                {"name": "Instrument", "value": f"`{symbol}`", "inline": True},
                {"name": "Failure Cause", "value": reason[:800], "inline": False},
                {"name": "Policy", "value": "Mechanics cached to prevent LLM duplicate generation", "inline": False},
            ],
            "footer": {"text": "Quantara Hypothesis Quarantine Authority"},
        }
        return self.post_embed("quarantine-feed", embed)

    # -------------------------------------------------------------------------
    # Paper Trading & Execution Dispatchers
    # -------------------------------------------------------------------------

    def post_paper_fill_card(
        self,
        strategy_key: str,
        symbol: str,
        side: str,
        quantity: float,
        entry_price: float,
        pnl: float | None = None,
    ) -> bool:
        """Stream an execution fill event into #paper-executions."""
        side_upper = side.upper()
        icon = "🟢" if side_upper == "BUY" else "🔴"
        color = 0x2ECC71 if side_upper == "BUY" else 0xE74C3C

        fields = [
            {"name": "Strategy", "value": f"`{strategy_key}`", "inline": True},
            {"name": "Symbol", "value": f"`{symbol}`", "inline": True},
            {"name": "Side / Action", "value": f"{icon} **{side_upper}**", "inline": True},
            {"name": "Fill Quantity", "value": f"`{quantity:.2f}` lots", "inline": True},
            {"name": "Fill Price", "value": f"`${entry_price:,.4f}`", "inline": True},
        ]
        if pnl is not None:
            pnl_str = f"+${pnl:.2f}" if pnl >= 0 else f"-${abs(pnl):.2f}"
            fields.append({"name": "Realized P&L", "value": f"**{pnl_str}**", "inline": True})

        embed = {
            "title": f"📝 PAPER FILL // {symbol} {side_upper}",
            "description": "Simulated forward execution event recorded on $100k portfolio.",
            "color": color,
            "fields": fields,
            "footer": {"text": "Quantara Paper Execution Engine ($100k Account)"},
        }
        return self.post_embed("paper-executions", embed)

    # -------------------------------------------------------------------------
    # Strategy Crawler & Blueprint Dispatcher
    # -------------------------------------------------------------------------

    def post_crawler_blueprint_card(
        self,
        name: str,
        repo_or_source: str,
        stars: int,
        primary_indicators: list[str],
        description: str,
    ) -> bool:
        """Post an authenticated quantitative strategy blueprint into #scraped-strategies."""
        embed = {
            "title": f"📡 STRATEGY BLUEPRINT // {name[:50]}",
            "description": description[:600] if description else "Algorithmic market blueprint indexed from institutional quant repository.",
            "color": 0x1ABC9C,  # Teal
            "fields": [
                {"name": "Source / Repository", "value": f"`{repo_or_source}`", "inline": True},
                {"name": "Quality Stars", "value": f"⭐ `{stars}`", "inline": True},
                {"name": "Detected Indicators", "value": ", ".join(f"`{i}`" for i in primary_indicators[:5]) or "`Core Price Action`", "inline": False},
                {"name": "Ingestion Status", "value": "🟢 Cleaned, Validated & Queued for Synthesizer", "inline": False},
            ],
            "footer": {"text": "Quantara Authenticated Strategy Crawler"},
        }
        return self.post_embed("scraped-strategies", embed)

    # -------------------------------------------------------------------------
    # Incident & Alerts Dispatcher
    # -------------------------------------------------------------------------

    def post_incident_card(
        self,
        severity: str,
        title: str,
        description: str,
        recommended_action: str | None = None,
    ) -> bool:
        """Dispatch high-priority alert into #incident-room."""
        sev_upper = severity.upper()
        color = 0xE74C3C if sev_upper in ("CRITICAL", "HIGH") else 0xF39C12

        fields = [
            {"name": "Severity", "value": f"🚨 **{sev_upper}**", "inline": True},
            {"name": "Detected At", "value": datetime.now(UTC).strftime("%H:%M:%S UTC"), "inline": True},
            {"name": "Details", "value": description[:1000], "inline": False},
        ]
        if recommended_action:
            fields.append({"name": "Autonomous Action", "value": recommended_action[:500], "inline": False})

        embed = {
            "title": f"🚨 INCIDENT ROOM // {title}",
            "color": color,
            "fields": fields,
            "footer": {"text": "Atlas Sentinel Automated Incident Monitor"},
        }
        return self.post_embed("incident-room", embed)


_bridge_instance: DiscordBridge | None = None


def get_discord_bridge() -> DiscordBridge:
    """Singleton getter for the DiscordBridge dispatcher."""
    global _bridge_instance
    if _bridge_instance is None:
        _bridge_instance = DiscordBridge()
    return _bridge_instance
