"""Immutable trade decision accountability records and canonical exit reason codes (Phase 1)."""

from __future__ import annotations

import functools
import hashlib
import json
import subprocess
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, text

from quantara.market_data import _ensure_utc

__all__ = [
    "EXIT_REASON_CODES",
    "TradeDecisionRecord",
    "build_trade_decision_payload",
    "compute_decision_sha256",
    "get_code_commit_hash",
    "normalize_exit_reason_code",
    "resolve_governance_context",
]

EXIT_REASON_CODES: frozenset[str] = frozenset(
    {
        "STOP_LOSS",
        "TAKE_PROFIT",
        "TIME_STOP",
        "WEEKEND_FLAT",
        "SIGNAL_EXIT",
        "RISK_BREACH",
        "KILL_SWITCH",
        "MANUAL",
        "REVERSAL",
        "UNKNOWN",
    }
)


def normalize_exit_reason_code(raw_reason: str | None) -> str:
    """Map pipeline/broker exit triggers to canonical exit_reason_code without guessing."""
    if not raw_reason:
        return "UNKNOWN"
    upper = raw_reason.strip().upper()
    if upper in EXIT_REASON_CODES:
        return upper
    if "STOP_LOSS" in upper or upper == "SL":
        return "STOP_LOSS"
    if "TAKE_PROFIT" in upper or upper == "TP":
        return "TAKE_PROFIT"
    if "TIME_STOP" in upper:
        return "TIME_STOP"
    if "WEEKEND" in upper:
        return "WEEKEND_FLAT"
    if "REVERSAL" in upper:
        return "REVERSAL"
    if "KILL_SWITCH" in upper:
        return "KILL_SWITCH"
    if "RISK" in upper or "FORTRESS" in upper:
        return "RISK_BREACH"
    if "MANUAL" in upper:
        return "MANUAL"
    if "SIGNAL" in upper or upper == "APPROVE":
        return "SIGNAL_EXIT"
    return "UNKNOWN"


@functools.lru_cache(maxsize=1)
def get_code_commit_hash() -> str:
    """Return current git HEAD short commit hash, or 'unknown' if unavailable."""
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short=12", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2.0,
        ).strip()
        return out or "unknown"
    except Exception:
        return "unknown"


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, datetime):
        return _ensure_utc(obj, field_name="timestamp").isoformat()
    if isinstance(obj, UUID):
        return str(obj)
    return str(obj)


def compute_decision_sha256(payload: dict[str, Any]) -> str:
    """Compute deterministic sha256 over canonical JSON of a trade decision payload."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=_json_default)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def resolve_governance_context(
    conn: Connection,
    *,
    strategy_id: str,
    account_id: UUID,
) -> dict[str, Any]:
    """Read-only lookup joining enrolled_strategies, governance_approvals, and evidence_packets."""
    row = conn.execute(
        text(
            """
            SELECT
                es.enrollment_id,
                es.enrolled_by,
                es.enrolled_at,
                ga.approval_id,
                ga.approval_type,
                ga.approved_by,
                ga.approved_at,
                ep.evidence_hash,
                ep.structure_hash,
                ep.params_hash,
                ep.target_state,
                ep.packet_json
            FROM trading.enrolled_strategies es
            LEFT JOIN LATERAL (
                SELECT approval_id, approval_type, approved_by, approved_at
                FROM registry.governance_approvals
                WHERE strategy_id = es.strategy_id
                ORDER BY approved_at DESC
                LIMIT 1
            ) ga ON TRUE
            LEFT JOIN LATERAL (
                SELECT evidence_hash, structure_hash, params_hash, target_state, packet_json
                FROM registry.evidence_packets
                WHERE strategy_id = es.strategy_id
                ORDER BY submitted_at DESC
                LIMIT 1
            ) ep ON TRUE
            WHERE es.strategy_id = :strategy_id
              AND es.account_id = :account_id
            ORDER BY es.active DESC, es.enrolled_at DESC
            LIMIT 1
            """
        ),
        {"strategy_id": strategy_id, "account_id": account_id},
    ).fetchone()

    if not row:
        return {}

    packet_json = row[11] if isinstance(row[11], dict) else {}
    return {
        "enrollment_id": str(row[0]) if row[0] else None,
        "enrolled_by": row[1],
        "enrolled_at": row[2].isoformat() if row[2] else None,
        "approval_id": str(row[3]) if row[3] else None,
        "scope": row[4] or row[10],
        "approved_by": row[5],
        "approved_at": row[6].isoformat() if row[6] else None,
        "evidence_packet_id": row[7],
        "structure_hash": row[8],
        "params_hash": row[9],
        "expected_win_rate": packet_json.get("win_rate"),
        "expected_expectancy": packet_json.get("expectancy"),
    }


def build_trade_decision_payload(
    *,
    client_order_id: str,
    order_id: UUID | None,
    strategy_id: str,
    account_id: UUID,
    symbol: str,
    side: str,
    decision_bar_close_at: datetime,
    data_mode: str,
    decision_reason: str,
    structure_hash: str | None = None,
    params_hash: str | None = None,
    code_commit_hash: str | None = None,
    enrollment_id: str | None = None,
    approval_id: str | None = None,
    enrolled_by: str | None = None,
    approved_at: str | None = None,
    evidence_packet_id: str | None = None,
    scope: str | None = None,
    features: dict[str, Any] | None = None,
    condition_funnel: list[str] | dict[str, Any] | None = None,
    theme: str | None = None,
    archetype: str | None = None,
    regime: str | None = None,
    planned_entry: Decimal | None = None,
    planned_stop: Decimal | None = None,
    planned_target: Decimal | None = None,
    planned_r_multiple: Decimal | None = None,
    risk_percent: Decimal | None = None,
    sizing_inputs: dict[str, Any] | None = None,
    expected_win_rate: Any = None,
    expected_expectancy: Any = None,
    tick_age_seconds: float | None = None,
    bar_age_seconds: float | None = None,
    warmup_status: str = "WARM",
) -> dict[str, Any]:
    """Construct canonical decision payload for sha256 hashing and persistence."""
    return {
        "client_order_id": client_order_id,
        "order_id": str(order_id) if order_id else None,
        "strategy_id": strategy_id,
        "account_id": str(account_id),
        "symbol": symbol,
        "side": side,
        "spec_hash": {
            "structure_hash": structure_hash or "unknown",
            "params_hash": params_hash or "unknown",
        },
        "code_commit_hash": code_commit_hash or get_code_commit_hash(),
        "governance": {
            "enrollment_id": enrollment_id,
            "approval_id": approval_id,
            "enrolled_by": enrolled_by,
            "approved_at": approved_at,
            "evidence_packet_id": evidence_packet_id,
            "scope": scope,
        },
        "decision_bar_close_at": _ensure_utc(
            decision_bar_close_at, field_name="decision_bar_close_at"
        ).isoformat(),
        "features": features or {},
        "condition_funnel": condition_funnel or [],
        "theme": theme,
        "archetype": archetype,
        "regime": regime,
        "plan": {
            "entry": str(planned_entry) if planned_entry is not None else None,
            "stop": str(planned_stop) if planned_stop is not None else None,
            "target": str(planned_target) if planned_target is not None else None,
            "r_multiple": str(planned_r_multiple) if planned_r_multiple is not None else None,
            "risk_percent": str(risk_percent) if risk_percent is not None else None,
            "sizing_inputs": sizing_inputs or {},
        },
        "expectations": {
            "win_rate": expected_win_rate,
            "expectancy": expected_expectancy,
        },
        "data_mode": data_mode,
        "feed_health": {
            "tick_age_seconds": tick_age_seconds,
            "bar_age_seconds": bar_age_seconds,
        },
        "warmup_status": warmup_status,
        "decision_reason": decision_reason,
    }


@dataclass(frozen=True)
class TradeDecisionRecord:
    """Immutable entry decision record linked by client_order_id."""

    client_order_id: str
    order_id: UUID | None
    strategy_id: str
    account_id: UUID
    symbol: str
    side: str
    decision_bar_close_at: datetime
    data_mode: str
    decision_reason: str
    canonical_json: dict[str, Any]
    decision_sha256: str

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> TradeDecisionRecord:
        return cls(
            client_order_id=str(payload["client_order_id"]),
            order_id=UUID(payload["order_id"]) if payload.get("order_id") else None,
            strategy_id=str(payload["strategy_id"]),
            account_id=UUID(str(payload["account_id"])),
            symbol=str(payload["symbol"]),
            side=str(payload["side"]),
            decision_bar_close_at=datetime.fromisoformat(str(payload["decision_bar_close_at"])),
            data_mode=str(payload["data_mode"]),
            decision_reason=str(payload["decision_reason"]),
            canonical_json=payload,
            decision_sha256=compute_decision_sha256(payload),
        )
