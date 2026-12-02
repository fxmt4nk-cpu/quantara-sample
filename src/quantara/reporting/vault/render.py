"""Pure deterministic Markdown rendering functions for the Quantara Obsidian Vault."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from quantara.reporting.vault.models import (
    GateResult,
    NeedsItem,
    StrategyRecord,
)
from quantara.reporting.vault.paths import safe_name

# --- Formatting Helpers ---


def fmt_money(val: Decimal | None) -> str:
    """Format a Decimal currency value strictly to two decimal places."""
    if val is None:
        return "0.00"
    return format(val.quantize(Decimal("0.01")), "f")


def cell(val: Any) -> str:
    """Escape text for inclusion in Markdown table cells."""
    if val is None:
        return ""
    text = str(val).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return text.replace("|", r"\|").strip()


def yaml_scalar(val: Any) -> str:
    """Render a Python value as a valid double-quoted YAML scalar or literal."""
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, Decimal):
        return json.dumps(fmt_money(val))
    if isinstance(val, (list, tuple)):
        items_str = ", ".join(yaml_scalar(item) for item in val)
        return f"[{items_str}]"
    return json.dumps(str(val), ensure_ascii=False)


def frontmatter(fields: list[tuple[str, Any]]) -> str:
    """Render YAML frontmatter preserving strict caller-defined key ordering."""
    lines = ["---"]
    for key, val in fields:
        lines.append(f"{key}: {yaml_scalar(val)}")
    lines.append("---")
    return "\n".join(lines)


# --- Strategy Blocking & Status Logic ---


def compute_blocking(rec: StrategyRecord) -> list[str]:
    """Determine why a strategy cannot yet graduate under Option B rules."""
    reasons: list[str] = []

    # 1. Sample size gate (N >= 30 live soak trades)
    if rec.live_trades < 30:
        needed = 30 - rec.live_trades
        reasons.append(f"needs {needed} more live trades")

    # 2. Origin check
    if rec.origin != "production":
        reasons.append(f"origin is {rec.origin} (must be production)")

    # 3. PnL check
    if rec.live_realized_pnl is not None and rec.live_realized_pnl <= Decimal("0"):
        reasons.append(f"live realized PnL ({fmt_money(rec.live_realized_pnl)}) is non-positive")

    # 4. Option B Statistical gates
    opt = rec.option_b
    if opt is None:
        if rec.live_trades >= 30:
            reasons.append("Option B statistics unavailable")
    else:
        # Sharpe 95% CI lower bound >= 1.30
        if opt.sharpe_ci_lower is None:
            reasons.append("Sharpe CI lower bound unavailable")
        elif opt.sharpe_ci_lower < 1.30:
            reasons.append(f"Sharpe CI lower bound {opt.sharpe_ci_lower:.2f} below 1.30")

        # Kelly fraction >= 0.05
        if opt.kelly is None:
            reasons.append("Kelly fraction unavailable")
        elif opt.kelly < 0.05:
            reasons.append(f"Kelly fraction {opt.kelly:.2f} below 0.05")

        # SQN >= 2.00
        if opt.sqn is None:
            reasons.append("Van Tharp SQN unavailable")
        elif opt.sqn < 2.00:
            reasons.append(f"Van Tharp SQN {opt.sqn:.2f} below 2.00")

        # Max drawdown <= 4.0%
        if opt.max_dd_pct is None:
            reasons.append("Max drawdown unavailable")
        elif opt.max_dd_pct > 4.0:
            reasons.append(f"Max drawdown {opt.max_dd_pct:.1f}% exceeds 4.0%")

    return reasons


def compute_status(rec: StrategyRecord) -> str:
    """Classify strategy status under Option B forward soak standard."""
    if rec.live_trades < 30:
        return "PENDING_SOAK"
    if rec.option_b is None:
        return "UNAVAILABLE"
    blocking = compute_blocking(rec)
    return "ELIGIBLE_FOR_REVIEW" if not blocking else "FAILING"


def _extract_instrument_tag(strategy_id: str) -> str:
    """Derive standard instrument tag from strategy ID if recognizable."""
    sid = strategy_id.upper()
    for sym in ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "BTCUSD", "ETHUSD", "AUDUSD", "USDCAD"):
        if sym in sid or sym.replace("USD", "_USD") in sid:
            return f"instrument/{sym}"
    return "instrument/UNKNOWN"


# --- Note Renderers ---


def render_strategy_note(rec: StrategyRecord, generated_at: datetime) -> str:
    """Render a standalone, actionable Obsidian note for an individual strategy."""
    status = compute_status(rec)
    blocking = compute_blocking(rec)
    pnl_str = fmt_money(rec.live_realized_pnl)
    last_trade_iso = rec.last_live_trade_at.isoformat() if rec.last_live_trade_at else None

    # Frontmatter in strict required key ordering
    fm_fields: list[tuple[str, Any]] = [
        ("type", "strategy"),
        ("strategy_id", rec.strategy_id),
        ("origin", rec.origin),
        ("account", rec.account_name),
        ("active", rec.active),
        ("status", status),
        ("option_b_progress", f"{rec.live_trades}/30"),
        ("live_trades", rec.live_trades),
        ("replay_trades", rec.replay_trades),
        ("unknown_trades", rec.unknown_trades),
        ("live_realized_pnl", pnl_str),
        ("last_live_trade_at", last_trade_iso),
        ("sharpe_ci_lower", rec.option_b.sharpe_ci_lower if rec.option_b else None),
        ("kelly", rec.option_b.kelly if rec.option_b else None),
        ("sqn", rec.option_b.sqn if rec.option_b else None),
        ("max_dd_pct", rec.option_b.max_dd_pct if rec.option_b else None),
        ("blocking", blocking),
        ("generated_at", generated_at.isoformat()),
        ("tags", ["quantara/strategy", _extract_instrument_tag(rec.strategy_id)]),
    ]

    lines = [
        frontmatter(fm_fields),
        "",
        f"# Strategy: `{rec.strategy_id}`",
        "",
        f"**Status**: `{status}` | **Option B Progress**: `{rec.live_trades}/30` live trades | **Live PnL**: `${pnl_str}`",
        f"**Account**: `{rec.account_name}` | **Origin**: `{rec.origin}` | **Enrolled**: `{rec.enrolled_at.strftime('%Y-%m-%d %H:%M UTC')}`",
        f"**Last Live Trade**: `{last_trade_iso or 'None recorded'}`",
        "",
        "## 🚫 Graduation Blockers",
    ]

    if not blocking:
        lines.append(
            "✅ **All Option B requirements satisfied.** Ready for Founder graduation review."
        )
    else:
        for b in blocking:
            lines.append(f"- ⚠️ {b}")

    lines.extend(
        [
            "",
            "## 📋 Option B Graduation Gate Checklist",
            f"- [{'x' if rec.live_trades >= 30 else ' '}] **Sample Size**: $\\ge 30$ completed live forward soak trades ({rec.live_trades}/30)",
            f"- [{'x' if rec.option_b and rec.option_b.sharpe_ci_lower is not None and rec.option_b.sharpe_ci_lower >= 1.30 else ' '}] **Sharpe 95% CI Lower Bound**: $\\ge 1.30$ ({f'{rec.option_b.sharpe_ci_lower:.2f}' if rec.option_b and rec.option_b.sharpe_ci_lower is not None else 'N/A'})",
            f"- [{'x' if rec.option_b and rec.option_b.kelly is not None and rec.option_b.kelly >= 0.05 else ' '}] **Realized Kelly Fraction**: $f^* \\ge 0.05$ ({f'{rec.option_b.kelly:.2f}' if rec.option_b and rec.option_b.kelly is not None else 'N/A'})",
            f"- [{'x' if rec.option_b and rec.option_b.sqn is not None and rec.option_b.sqn >= 2.00 else ' '}] **Van Tharp SQN**: $\\ge 2.00$ ({f'{rec.option_b.sqn:.2f}' if rec.option_b and rec.option_b.sqn is not None else 'N/A'})",
            f"- [{'x' if rec.option_b and rec.option_b.max_dd_pct is not None and rec.option_b.max_dd_pct <= 4.0 else ' '}] **Realized Max Drawdown**: $\\le 4.0\\%$ ({f'{rec.option_b.max_dd_pct:.1f}%' if rec.option_b and rec.option_b.max_dd_pct is not None else 'N/A'})",
            f"- [{'x' if rec.live_realized_pnl is not None and rec.live_realized_pnl > Decimal('0') else ' '}] **Positive Realized PnL**: (${pnl_str})",
            f"- [{'x' if rec.origin == 'production' else ' '}] **Production Origin**: strictly non-test account ({rec.origin})",
            "",
            "## 📜 Recent Live Executions (Last 20)",
        ]
    )

    if not rec.recent_live_trades:
        lines.append("*No completed live executions recorded yet.*")
    else:
        lines.extend(
            [
                "| Fill Time (UTC) | Execution Kind | Realized PnL | Data Mode |",
                "| :--- | :--- | :--- | :--- |",
            ]
        )
        for t in rec.recent_live_trades[:20]:
            lines.append(
                f"| {cell(t.filled_at.strftime('%Y-%m-%d %H:%M:%S'))} | "
                f"{cell(t.execution_kind or 'TRADE')} | "
                f"${cell(fmt_money(t.realized_pnl))} | "
                f"`{cell(t.data_mode)}` |"
            )

    lines.extend(
        [
            "",
            "## 🔬 Alpha Factory Funnel Events (Last 30)",
        ]
    )

    if not rec.funnel:
        lines.append("*No factory funnel events linked directly to this strategy ID.*")
    else:
        lines.extend(
            [
                "| Recorded At (UTC) | Cycle ID | Stage | Status | Rejection Reason |",
                "| :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for ev in rec.funnel[:30]:
            lines.append(
                f"| {cell(ev.recorded_at.strftime('%Y-%m-%d %H:%M:%S'))} | "
                f"`{cell(ev.cycle_id[:8])}` | "
                f"`{cell(ev.stage)}` | "
                f"`{cell(ev.status)}` | "
                f"{cell(ev.rejection_reason or '-')} |"
            )

    lines.extend(
        [
            "",
            "---",
            "**Navigation**: [[generated/strategies/INDEX|Fleet Index]] | [[generated/status/readiness|Readiness Gates]] | [[generated/TODAY|Today's Overview]]",
        ]
    )

    return "\n".join(lines)


def render_strategy_index(
    records: Sequence[StrategyRecord],
    generated_at: datetime,
) -> str:
    """Render the master strategy fleet index table."""
    # Deterministic sort: status (ELIGIBLE -> PENDING -> FAILING -> UNAVAILABLE), live_trades desc, id asc
    status_priority = {
        "ELIGIBLE_FOR_REVIEW": 0,
        "PENDING_SOAK": 1,
        "FAILING": 2,
        "UNAVAILABLE": 3,
    }

    sorted_records = sorted(
        records,
        key=lambda r: (
            status_priority.get(compute_status(r), 99),
            -r.live_trades,
            r.strategy_id,
        ),
    )

    fm_fields: list[tuple[str, Any]] = [
        ("type", "index"),
        ("total_strategies", len(records)),
        ("generated_at", generated_at.isoformat()),
    ]

    lines = [
        frontmatter(fm_fields),
        "",
        "# Strategy Fleet Index",
        "",
        f"**Active Fleet Size**: {len(records)} enrolled strategies",
        f"**Last Sync**: {generated_at.strftime('%Y-%m-%d %H:%M:%S UTC')}",
        "",
        "## 🎯 Closest to Option B Graduation (Top 10)",
    ]

    # Closest: production strategies with live_trades > 0 sorted by live_trades desc
    top_candidates = [
        r
        for r in sorted_records
        if compute_status(r) in ("ELIGIBLE_FOR_REVIEW", "PENDING_SOAK") and r.origin == "production"
    ][:10]

    if not top_candidates:
        lines.append("*No candidate strategies currently in forward soak.*")
    else:
        lines.extend(
            [
                "| Strategy | Account | Progress | Realized PnL | Blocking Issues |",
                "| :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for r in top_candidates:
            s_name = safe_name(r.strategy_id)
            link = f"[[generated/strategies/{s_name}|{r.strategy_id}]]"
            b_summary = "; ".join(compute_blocking(r)[:2]) or "None (Ready)"
            lines.append(
                f"| {link} | `{cell(r.account_name)}` | `{r.live_trades}/30` | "
                f"${cell(fmt_money(r.live_realized_pnl))} | {cell(b_summary)} |"
            )

    lines.extend(
        [
            "",
            "## 📊 All Enrolled Strategies",
            "| Strategy ID | Origin | Status | Progress | Live | Replay | PnL | Primary Blockers |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
    )

    for r in sorted_records:
        s_name = safe_name(r.strategy_id)
        link = f"[[generated/strategies/{s_name}|{r.strategy_id}]]"
        status = compute_status(r)
        blockers = "; ".join(compute_blocking(r)[:2]) or "None"
        lines.append(
            f"| {link} | `{cell(r.origin)}` | `{cell(status)}` | `{r.live_trades}/30` | "
            f"{r.live_trades} | {r.replay_trades} | "
            f"${cell(fmt_money(r.live_realized_pnl))} | {cell(blockers)} |"
        )

    lines.extend(
        [
            "",
            "---",
            "**Navigation**: [[generated/TODAY|Today's Overview]] | [[generated/status/readiness|Readiness Gates]] | [[generated/status/NEEDS_FOUNDER|Needs Founder]]",
        ]
    )

    return "\n".join(lines)


def render_today(data: dict[str, Any], generated_at: datetime) -> str:
    """Render TODAY.md daily dashboard note."""
    fm_fields: list[tuple[str, Any]] = [
        ("type", "today"),
        ("feed_mode", data.get("feed_mode", "UNKNOWN")),
        ("sprints_24h", data.get("sprints_24h", 0)),
        ("generated_at", generated_at.isoformat()),
    ]

    lines = [
        frontmatter(fm_fields),
        "",
        "# Quantara Daily System Dashboard",
        f"**Generated**: `{generated_at.strftime('%Y-%m-%d %H:%M:%S UTC')}`",
        "",
        "## 📡 Market Data Feed & Bridge Health",
        f"- **Feed Mode**: `{cell(data.get('feed_mode', 'HISTORICAL_REPLAY'))}`",
        f"- **Bridge Tick Staleness**: `{cell(data.get('tick_staleness', 'N/A'))}`",
        f"- **Calendar Status**: `{cell(data.get('calendar_status', 'OPEN'))}`",
        "",
        "## 🧠 Alpha Factory Activity (Last 24h)",
        f"- **Total Sprints Executed**: `{data.get('sprints_24h', 0)}`",
        f"- **Pass / Rejection Ratio**: `{data.get('passed_24h', 0)} passed` / `{data.get('rejected_24h', 0)} rejected`",
        "",
        "### Top Rejection Reasons (24h)",
    ]

    rejections = data.get("top_rejections", [])
    if not rejections:
        lines.append("*No rejections recorded in last 24h.*")
    else:
        for reason, count in rejections[:5]:
            lines.append(f"- **{cell(reason)}**: {count} cycles")

    lines.extend(
        [
            "",
            "## 🛡️ Active Readiness Gates Overview",
            f"- **Passing**: `{data.get('gates_passed_count', 0)} / 7`",
            f"- **Failing**: `{data.get('gates_failed_count', 0)} / 7`",
            "",
            "## 🤖 Daemons Health & Git HEAD Match",
        ]
    )

    daemons = data.get("daemons", [])
    if not daemons:
        lines.append("*No registered daemons in health monitor.*")
    else:
        lines.extend(
            [
                "| Daemon | PID | Status | Commit Match | Started At |",
                "| :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for d in sorted(daemons, key=lambda x: str(x.get("daemon_name", ""))):
            lines.append(
                f"| `{cell(d.get('daemon_name'))}` | `{cell(d.get('pid'))}` | "
                f"`{cell(d.get('status'))}` | `{cell('MATCH' if not d.get('is_stale') else 'MISMATCH')}` | "
                f"{cell(d.get('started_at', 'unknown')[:19])} |"
            )

    lines.extend(
        [
            "",
            "---",
            "**Navigation**: [[generated/strategies/INDEX|Strategy Fleet]] | [[generated/status/NEEDS_FOUNDER|Needs Founder Actions]] | [[generated/status/readiness|Readiness Details]]",
        ]
    )

    return "\n".join(lines)


def render_daily_digest(digest: dict[str, Any], generated_at: datetime) -> str:
    """Render daily archive digest note."""
    date_str = digest.get("date", generated_at.strftime("%Y-%m-%d"))
    fm_fields: list[tuple[str, Any]] = [
        ("type", "daily_digest"),
        ("date", date_str),
        ("generated_at", generated_at.isoformat()),
    ]

    lines = [
        frontmatter(fm_fields),
        "",
        f"# Daily Factory Digest: {date_str}",
        f"- **Total Research Sprints**: `{digest.get('total_sprints', 0)}`",
        f"- **Hypotheses Tested**: `{digest.get('hypotheses_tested', 0)}`",
        f"- **Pre-flight Pass Rate**: `{digest.get('preflight_pass_rate', '0%')}`",
        f"- **WFO Evaluated**: `{digest.get('wfo_evaluated', 0)}`",
        f"- **OOS Validated**: `{digest.get('oos_validated', 0)}`",
        "",
        "### Funnel Summary",
    ]

    stages = digest.get("stage_breakdown", {})
    if not stages:
        lines.append("*No stage breakdown available.*")
    else:
        for stg, cnt in sorted(stages.items()):
            lines.append(f"- **{cell(stg)}**: {cnt} events")

    lines.extend(
        [
            "",
            "---",
            "[[generated/TODAY|Return to Today's Dashboard]]",
        ]
    )

    return "\n".join(lines)


def render_weekly_report(data: dict[str, Any], generated_at: datetime) -> str:
    """Render weekly institutional fleet performance report note."""
    week_str = data.get("week_label", generated_at.strftime("%Y-W%W"))
    fm_fields: list[tuple[str, Any]] = [
        ("type", "weekly_report"),
        ("week", week_str),
        ("generated_at", generated_at.isoformat()),
    ]

    lines = [
        frontmatter(fm_fields),
        "",
        f"# Weekly Fleet Performance & Research Report: {week_str}",
        f"**Report Period Ending**: `{generated_at.strftime('%Y-%m-%d %H:%M UTC')}`",
        "",
        "## 📈 Fleet Segregation",
    ]

    fleet = data.get("fleet_by_origin", {})
    for origin in ("production", "test", "dogfood"):
        lines.append(f"- **{origin.capitalize()} Fleet**: `{fleet.get(origin, 0)}` strategies")

    lines.extend(
        [
            "",
            "## 🔬 Factory 7-Day Funnel Performance",
            f"- **Total Cycles**: `{data.get('total_cycles_7d', 0)}`",
            f"- **OOS Validated Alphas**: `{data.get('oos_validated_7d', 0)}`",
            f"- **Estimated Compute Burn**: `${cell(data.get('compute_cost_7d', '0.00'))}`",
            "",
            "## 🛡️ Option B Soak Near-Misses",
        ]
    )

    near_misses = data.get("near_misses", [])
    if not near_misses:
        lines.append("*No strategies currently within 10 trades of graduation.*")
    else:
        for nm in near_misses:
            lines.append(
                f"- `[[generated/strategies/{safe_name(nm['strategy_id'])}|{nm['strategy_id']}]]`: {nm['live_trades']}/30 live trades"
            )

    lines.extend(
        [
            "",
            "---",
            "[[generated/TODAY|Today's Overview]] | [[generated/strategies/INDEX|All Strategies]]",
        ]
    )

    return "\n".join(lines)


def render_readiness(gates: Sequence[GateResult], generated_at: datetime) -> str:
    """Render readiness gates audit note."""
    fm_fields: list[tuple[str, Any]] = [
        ("type", "readiness"),
        ("total_gates", len(gates)),
        ("passed_count", sum(1 for g in gates if g.passed)),
        ("generated_at", generated_at.isoformat()),
    ]

    lines = [
        frontmatter(fm_fields),
        "",
        "# Capital Readiness Gates Status",
        f"**Audit Timestamp**: `{generated_at.strftime('%Y-%m-%d %H:%M:%S UTC')}`",
        "",
        "| Gate ID | Gate Name | Status | Details |",
        "| :--- | :--- | :--- | :--- |",
    ]

    for g in sorted(gates, key=lambda x: x.gate_id):
        badge = "✅ PASS" if g.passed else "❌ FAIL"
        lines.append(
            f"| `{cell(g.gate_id)}` | {cell(g.description)} | **{badge}** | {cell(g.detail)} |"
        )

    lines.extend(
        [
            "",
            "---",
            "[[generated/TODAY|Today's Overview]] | [[generated/status/NEEDS_FOUNDER|Needs Founder Actions]]",
        ]
    )

    return "\n".join(lines)


def render_needs_founder(items: Sequence[NeedsItem], generated_at: datetime) -> str:
    """Render actionable founder decision list."""
    fm_fields: list[tuple[str, Any]] = [
        ("type", "needs_founder"),
        ("action_count", len(items)),
        ("generated_at", generated_at.isoformat()),
    ]

    lines = [
        frontmatter(fm_fields),
        "",
        "# 👔 Needs Founder Action Ledger",
        f"**Generated**: `{generated_at.strftime('%Y-%m-%d %H:%M:%S UTC')}`",
        "",
    ]

    if not items:
        lines.append("🎉 **No action items pending founder attention.** All systems healthy.")
    else:
        for idx, item in enumerate(items, 1):
            lines.extend(
                [
                    f"### {idx}. {cell(item.title)}",
                    f"- **Detail**: {cell(item.detail)}",
                    f"- **Source**: `{cell(item.source)}`",
                    "",
                ]
            )

    lines.extend(
        [
            "---",
            "[[generated/TODAY|Today's Overview]] | [[generated/status/readiness|Readiness Gates]]",
        ]
    )

    return "\n".join(lines)


# --- Static Scaffold Files & Templates ---

HOME_MD = """# Quantara Founder Executive Dashboard

Welcome to the **Quantara Quantitative Trading & Research Vault**. This is your private, read-only operational cockpit for strategy monitoring, Alpha Factory diagnostics, and capital allocation gates.

## 🧭 Command Centers
- 📅 **[[generated/TODAY|Today's System Dashboard]]**: Live market feed, daemon health, and 24h sprint metrics.
- 📈 **[[generated/strategies/INDEX|Strategy Fleet Index]]**: Real-time status of all 41+ forward soak strategies.
- 🗺️ **[[generated/pipeline.canvas|Pipeline Architecture Canvas]]**: Visual interactive topology of the 4-stage quant lifecycle.
- 🛡️ **[[generated/status/readiness|Capital Readiness Gates]]**: Machine-checkable status for institutional funding.
- 👔 **[[generated/status/NEEDS_FOUNDER|Needs Founder Actions]]**: Critical items awaiting your decision or review.
- 📚 **[[repo_docs/adr|Architecture Decision Records (ADRs)]]**: Technical specifications and core system invariants.

## ✍️ Founder Workspace
- 📝 **[[founder_notes/|Founder Private Notes]]**: Your personal thinking space. The automated exporter will **never** read, edit, or list files in this folder.
- 📑 **[[templates/decision_record|New Decision Record Template]]**
- 📑 **[[templates/strategy_review|Strategy Review Template]]**
- 📑 **[[templates/prop_rules|Prop Firm Rule Sheet Template]]**

---
*Generated by Quantara Vault Exporter. Never paste secrets, credentials, or private keys into notes.*
"""

README_VAULT_MD = """# Quantara Obsidian Vault Rules & Operations

This Obsidian vault provides a continuous, one-way export of Quantara's production and research telemetry for the Founder & CIO.

## 1. Directory Structure
- `generated/`: **OVERWRITTEN AUTOMATICALLY**. Do not edit files here by hand; your changes will be overwritten on the next sync cycle.
- `repo_docs/`: Read-only mirror of core system documentation and architecture records.
- `founder_notes/`: **HUMAN-ONLY WORKSPACE**. The automated exporter is cryptographically and logically prohibited from touching this directory.
- `templates/`: Markdown templates for founder decisions and strategy reviews.

## 2. Security & Redaction
- The exporter runs strict regex screening before writing any file. Passwords, connection DSNs, API tokens, webhook URLs, and private keys are blocked fail-closed.
- **Rule for Founder**: Never paste real API keys, broker passwords, or cryptographic secrets into notes.

## 3. How to Sync to Phone or Laptop
- **Option A (Private Git)**: Initialize a private Git repository inside this vault folder (ensure `.obsidian/` is kept local). Push to private GitHub or GitLab.
- **Option B (Syncthing / iCloud)**: Point Syncthing or iCloud Drive to this folder for real-time synchronization across your devices.
"""

TEMPLATE_DECISION_RECORD_MD = """# Decision Record: [Title]

- **Date**: YYYY-MM-DD
- **Decision Maker**: Jay (Founder & CIO)
- **Status**: [PROPOSED | APPROVED | REJECTED]

## 1. Context & Problem
[What problem or opportunity are we addressing?]

## 2. Decision
[What was decided?]

## 3. Evidence & Links
- Strategy link: [[generated/strategies/example|Strategy Name]]
- Readiness Gate: [[generated/status/readiness|Readiness Gates]]

## 4. Risks & Mitigations
- **Risk**: [Identified risk]
  - **Mitigation**: [How we manage it]

## 5. What Would Change My Mind
- [Specific quantifiable metric or event that would reverse this decision]
"""

TEMPLATE_STRATEGY_REVIEW_MD = """# Strategy Review: [Strategy ID]

- **Review Date**: YYYY-MM-DD
- **Reviewer**: Jay (Founder & CIO)
- **Current Status**: [PENDING_SOAK | ELIGIBLE_FOR_REVIEW | QUARANTINED]

## 1. Performance Observations
- **Option B Progress**: X / 30 trades
- **Observed Sharpe**:
- **Drawdown Behavior**:

## 2. Regime Analysis
- Behavior during trending periods:
- Behavior during high-volatility / news events:

## 3. Graduation Verdict
- [ ] Maintain in Soak
- [ ] Graduate to Live Capital
- [ ] Quarantine / Decommission
"""

TEMPLATE_PROP_RULES_MD = """# Prop Firm Rules Sheet: [Firm Name]

- **Firm Name**:
- **Account Size**: $100,000
- **Evaluation Fee**: $
- **Source URL**:

## Limits & Hard Rules
- **Daily Loss Limit**: % ($)
- **Maximum Drawdown**: % ($) [Trailing / Static / Equity]
- **Minimum Trading Days**:
- **Weekend Holding**: [Allowed / Prohibited]
- **News Trading Rule**: [Restrictions during red-folder news]
- **Consistency Rule**: [E.g., No single trade > 30% of total profit]
- **EA / Automated Trading**: [Allowed / Prohibited / Specific IP required]
"""
