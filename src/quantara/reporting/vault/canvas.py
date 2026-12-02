"""JSON Canvas 1.0 generator for Quantara trading & research pipeline."""

from __future__ import annotations

import json
from typing import Any


def generate_pipeline_canvas(soak_count: int = 41, live_count: int = 0) -> str:
    """Generate a valid JSON Canvas 1.0 pipeline diagram.

    Visualizes:
    Alpha Factory -> Forward Soak Fleet -> Option B Gate -> Live Vantage MT5.
    """
    nodes: list[dict[str, Any]] = [
        {
            "id": "node_factory",
            "type": "text",
            "x": -640,
            "y": -180,
            "width": 340,
            "height": 360,
            "color": "6",  # Purple
            "text": (
                "### 🧠 Alpha Factory\n"
                "**Autonomous Hypothesis & Validation Lab**\n\n"
                "1. **LLM Hypothesis**: Hermes autonomously proposes anomaly models.\n"
                "2. **Pre-flight Screen**: Microsecond fast-screening for edge & syntax.\n"
                "3. **Walk-Forward (WFO)**: Dynamic parameter optimization.\n"
                "4. **OOS Validation**: Sealed holdout evaluation with zero lookahead.\n\n"
                "*Output: Mathematically signed canonical strategy specifications.*"
            ),
        },
        {
            "id": "node_soak",
            "type": "text",
            "x": -180,
            "y": -180,
            "width": 340,
            "height": 360,
            "color": "5",  # Cyan
            "text": (
                "### 📈 Forward Soak Fleet\n"
                "**Cockpit: Vantage MT5 Paper ($100k)**\n\n"
                f"- **Active Fleet**: `{soak_count} Strategies`\n"
                "- **Allowed Universe**: Forex majors, XAU/USD, BTC & ETH\n"
                "- **Execution**: Causal closed-bar, pure Decimal (ADR-12/14)\n"
                "- **Sizing**: Dynamic percentage equity risk (Zero lot caps)\n"
                "- **Weekend Close**: Flat Friday 21:00 UTC (Zero gap risk)\n\n"
                "*Live fill, slippage, and spread latency monitoring.*"
            ),
        },
        {
            "id": "node_gate",
            "type": "text",
            "x": 280,
            "y": -200,
            "width": 360,
            "height": 400,
            "color": "3",  # Yellow / Amber
            "text": (
                "### 🛡️ Option B Graduation Gate\n"
                "**Institutional Risk & Statistical Proof (LOCKED)**\n\n"
                "All 5 criteria must pass concurrently:\n"
                "- 📊 **Sample Size**: $N \\ge 20$ completed live soak trades\n"
                "- 📈 **Sharpe Ratio**: Out-of-sample $\\text{Sharpe} \\ge 1.30$\n"
                "- ⚖️ **Kelly Edge**: Realized $f^* \\ge 0.05$ (Positive expectancy)\n"
                "- 📐 **Quality Index**: Van Tharp $\\text{SQN} \\ge 2.00$\n"
                "- 🛡️ **Drawdown Limit**: Realized $\\text{DD} \\le 4.0\\%$\n\n"
                "*Enforced every 60s by Lifecycle Supervisor.*"
            ),
        },
        {
            "id": "node_live",
            "type": "text",
            "x": 760,
            "y": -180,
            "width": 340,
            "height": 360,
            "color": "4",  # Green
            "text": (
                "### 👔 Live Vantage MT5 Capital\n"
                "**Institutional Production Allocation**\n\n"
                f"- **Graduated Strategies**: `{live_count} Live Strategies`\n"
                "- **Capital Authority**: Jay (Founder & CIO)\n"
                "- **Risk Governance**: Deterministic FORTRESS limits\n"
                "- **Auditability**: Complete execution journal & drift detection\n\n"
                "*Zero unverified strategies ever receive live capital.*"
            ),
        },
    ]

    edges: list[dict[str, Any]] = [
        {
            "id": "edge_factory_to_soak",
            "fromNode": "node_factory",
            "fromSide": "right",
            "toNode": "node_soak",
            "toSide": "left",
            "toEnd": "arrow",
            "label": "Promote OOS Passed",
        },
        {
            "id": "edge_soak_to_gate",
            "fromNode": "node_soak",
            "fromSide": "right",
            "toNode": "node_gate",
            "toSide": "left",
            "toEnd": "arrow",
            "label": "20+ Soak Trades",
        },
        {
            "id": "edge_gate_to_live",
            "fromNode": "node_gate",
            "fromSide": "right",
            "toNode": "node_live",
            "toSide": "left",
            "toEnd": "arrow",
            "label": "CIO Graduation Approval",
        },
    ]

    canvas_data = {
        "nodes": nodes,
        "edges": edges,
    }

    return json.dumps(canvas_data, indent=2)
