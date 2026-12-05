"""Strategy Knowledge Base for Quantara Alpha Factory & Hermes Agent (ADR-18, ADR-23).

Maintains persistent institutional memory of hypotheses, parameter tests,
multi-gate evaluation metrics, failure diagnostics, and distilled AI rules.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

from dotenv import load_dotenv
from sqlalchemy import text

load_dotenv(".env", override=False)
from quantara.database import create_database_engine  # noqa: E402

logger = logging.getLogger("quantara.factory.knowledge_base")


@dataclass
class KnowledgeEntry:
    knowledge_id: str
    strategy_id: str
    symbol: str
    timeframe: str
    regime_type: str
    conditions_json: dict[str, Any]
    parameters_json: dict[str, Any]
    validation_metrics: dict[str, Any]
    gate_verdict: str
    reason_codes: list[str]
    ai_failure_analysis: str | None = None
    ai_learned_rules: list[str] = field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None


class StrategyKnowledgeBase:
    """PostgreSQL-backed persistent knowledge base for Alpha Factory."""

    def __init__(self, db_url: Any = None, engine: Any = None) -> None:
        if engine is not None:
            self.engine = engine
        elif isinstance(db_url, dict):
            self.engine = create_database_engine(db_url)
        else:
            self.engine = create_database_engine()

    def record_trial(
        self,
        strategy_id: str,
        symbol: str,
        timeframe: str,
        regime_type: str,
        conditions: dict[str, Any],
        parameters: dict[str, Any],
        validation_metrics: dict[str, Any],
        gate_verdict: str,
        reason_codes: list[str],
        ai_failure_analysis: str | None = None,
        ai_learned_rules: list[str] | None = None,
        hypothesis_id: UUID | None = None,
        is_trusted: bool = True,
        kb_version: str = "v2",
        requested_theme: str | None = None,
        executed_theme: str | None = None,
        outcome_class: str | None = None,
    ) -> str:
        """Insert a completed trial record into the strategy knowledge base."""
        knowledge_id = str(uuid4())
        learned_rules = ai_learned_rules or []

        stmt = text(
            """
            INSERT INTO experiments.strategy_knowledge_base (
                knowledge_id,
                strategy_id,
                hypothesis_id,
                symbol,
                timeframe,
                regime_type,
                conditions_json,
                parameters_json,
                validation_metrics,
                gate_verdict,
                reason_codes,
                ai_failure_analysis,
                ai_learned_rules,
                is_trusted,
                kb_version,
                requested_theme,
                executed_theme,
                outcome_class,
                created_at,
                updated_at
            ) VALUES (
                :knowledge_id,
                :strategy_id,
                :hypothesis_id,
                :symbol,
                :timeframe,
                :regime_type,
                :conditions_json,
                :parameters_json,
                :validation_metrics,
                :gate_verdict,
                :reason_codes,
                :ai_failure_analysis,
                :ai_learned_rules,
                :is_trusted,
                :kb_version,
                :requested_theme,
                :executed_theme,
                :outcome_class,
                NOW(),
                NOW()
            )
            RETURNING knowledge_id;
            """
        )

        with self.engine.begin() as conn:
            conn.execute(
                stmt,
                {
                    "knowledge_id": knowledge_id,
                    "strategy_id": strategy_id,
                    "hypothesis_id": str(hypothesis_id) if hypothesis_id else None,
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "regime_type": regime_type,
                    "conditions_json": json.dumps(conditions, default=str),
                    "parameters_json": json.dumps(parameters, default=str),
                    "validation_metrics": json.dumps(validation_metrics, default=str),
                    "gate_verdict": str(gate_verdict)[:64] if gate_verdict else "UNKNOWN",
                    "reason_codes": json.dumps(reason_codes, default=str),
                    "ai_failure_analysis": ai_failure_analysis,
                    "ai_learned_rules": json.dumps(learned_rules, default=str),
                    "is_trusted": is_trusted,
                    "kb_version": kb_version,
                    "requested_theme": requested_theme,
                    "executed_theme": executed_theme,
                    "outcome_class": outcome_class,
                },
            )

        logger.info(
            "Recorded trial %s for %s (%s) -> Verdict: %s",
            strategy_id,
            symbol,
            regime_type,
            gate_verdict,
        )
        return knowledge_id

    def update_ai_analysis(
        self,
        strategy_id: str,
        ai_failure_analysis: str,
        ai_learned_rules: list[str],
    ) -> bool:
        """Update the AI diagnosis and learned rules for a strategy."""
        stmt = text(
            """
            UPDATE experiments.strategy_knowledge_base
            SET ai_failure_analysis = :ai_failure_analysis,
                ai_learned_rules = :ai_learned_rules,
                updated_at = NOW()
            WHERE strategy_id = :strategy_id;
            """
        )
        with self.engine.begin() as conn:
            result = conn.execute(
                stmt,
                {
                    "strategy_id": strategy_id,
                    "ai_failure_analysis": ai_failure_analysis,
                    "ai_learned_rules": json.dumps(ai_learned_rules),
                },
            )
            return bool(result.rowcount > 0)

    def query_trials(
        self,
        symbol: str | None = None,
        regime_type: str | None = None,
        gate_verdict: str | None = None,
        limit: int = 20,
        trusted_only: bool = True,
    ) -> list[dict[str, Any]]:
        """Query historical trials matching specified filters, excluding untrusted trials by default."""
        query_parts = ["SELECT * FROM experiments.strategy_knowledge_base WHERE 1=1"]
        params: dict[str, Any] = {"limit": limit}

        if trusted_only:
            query_parts.append("AND is_trusted = TRUE")
        if symbol:
            query_parts.append("AND symbol = :symbol")
            params["symbol"] = symbol
        if regime_type:
            query_parts.append("AND regime_type = :regime_type")
            params["regime_type"] = regime_type
        if gate_verdict:
            query_parts.append("AND gate_verdict = :gate_verdict")
            params["gate_verdict"] = gate_verdict

        query_parts.append("ORDER BY created_at DESC LIMIT :limit")
        stmt = text(" ".join(query_parts))

        with self.engine.connect() as conn:
            rows = conn.execute(stmt, params).mappings().fetchall()
            return [dict(row) for row in rows]

    def get_learned_rules(self, symbol: str | None = None, trusted_only: bool = True) -> list[str]:
        """Aggregate all distilled AI rules for a given symbol, excluding untrusted runs by default."""
        query = "SELECT ai_learned_rules FROM experiments.strategy_knowledge_base WHERE ai_learned_rules != '[]'::jsonb"
        params: dict[str, Any] = {}
        if trusted_only:
            query += " AND is_trusted = TRUE"
        if symbol:
            query += " AND symbol = :symbol"
            params["symbol"] = symbol
        query += " ORDER BY created_at DESC LIMIT 50"

        rules: list[str] = []
        with self.engine.connect() as conn:
            rows = conn.execute(text(query), params).fetchall()
            for (row_rules,) in rows:
                if isinstance(row_rules, list):
                    rules.extend(row_rules)
                elif isinstance(row_rules, str):
                    try:
                        parsed = json.loads(row_rules)
                        if isinstance(parsed, list):
                            rules.extend(parsed)
                    except json.JSONDecodeError:
                        pass
        return list(dict.fromkeys(rules))  # Deduplicate preserving order

    def has_evaluated_hashes(
        self,
        structure_hash: str,
        params_hash: str,
        lookback_hours: int = 48,
    ) -> bool:
        """Check whether an identical (dedup_structure_hash, params_hash) spec was recently evaluated."""
        stmt = text(
            """
            SELECT 1
            FROM experiments.strategy_knowledge_base
            WHERE created_at >= NOW() - make_interval(hours => :hrs)
              AND (
                    conditions_json->>'dedup_structure_hash' = :sh
                    OR conditions_json->>'structure_hash' = :sh
              )
              AND conditions_json->>'params_hash' = :ph
            LIMIT 1;
            """
        )
        try:
            with self.engine.connect() as conn:
                row = conn.execute(
                    stmt,
                    {"sh": structure_hash, "ph": params_hash, "hrs": lookback_hours},
                ).fetchone()
            return row is not None
        except Exception as exc:
            logger.debug("Hash deduplication lookup skipped: %s", exc)
            return False

    def seed_initial_champions(self) -> int:
        """Disabled in Phase 3.1: never seed hardcoded synthetic champions as trusted KB rows.

        Marks any legacy seeded rows as untrusted (is_trusted=FALSE) without deleting data.
        """
        self.demote_unverified_seeded_champions()
        return 0

    def demote_unverified_seeded_champions(self) -> int:
        """Mark legacy hardcoded champion seeds as is_trusted=FALSE without deleting."""
        try:
            with self.engine.begin() as conn:
                res = conn.execute(
                    text(
                        """
                        UPDATE experiments.strategy_knowledge_base
                        SET is_trusted = FALSE
                        WHERE is_trusted = TRUE
                          AND ai_failure_analysis LIKE 'Passed all 5 ADR validation gates.%'
                        """
                    )
                )
                return int(res.rowcount or 0)
        except Exception as exc:
            logger.debug("demote_unverified_seeded_champions skipped: %s", exc)
            return 0
