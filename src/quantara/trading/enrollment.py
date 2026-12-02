"""Paper Enrollment Gate (Phase 5 promotion bridge to Phase 6 paper execution)."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, Engine, text

from quantara.accounts.isolation import is_explicit_test_account
from quantara.fortress.types import FortressPolicyConfig
from quantara.strategies.identity import compute_params_hash, compute_structure_hash
from quantara.strategies.spec import classify_strategy_origin
from quantara.trading.types import EnrolledStrategy

__all__ = [
    "PaperEnrollmentGate",
    "DEFAULT_PAPER_ACCOUNT_ID",
    "is_explicit_test_account",
    "promote_and_enroll_strategy",
]

logger = logging.getLogger(__name__)

DEFAULT_PAPER_ACCOUNT_ID = UUID("a0000000-0000-4000-8000-000000000001")


def promote_and_enroll_strategy(
    strategy_id: str,
    spec_json_str: str,
    validation_scope: dict[str, Any] | None = None,
    promoted_by: str = "Alpha_Factory",
    account_id: UUID = DEFAULT_PAPER_ACCOUNT_ID,
    policy_config: FortressPolicyConfig | None = None,
    engine: Engine | None = None,
    origin: str | None = None,
) -> EnrolledStrategy:
    """Register promoted strategy in registry schema and enroll into paper execution."""
    if engine is None:
        from quantara.database import create_database_engine

        engine = create_database_engine()

    if policy_config is None:
        policy_config = FortressPolicyConfig()

    if validation_scope is None:
        validation_scope = {}

    try:
        spec_dict = json.loads(spec_json_str) if isinstance(spec_json_str, str) else spec_json_str
    except Exception:
        spec_dict = {}

    strat_origin = classify_strategy_origin(
        strategy_id, origin or (spec_dict.get("origin") if isinstance(spec_dict, dict) else None)
    )

    now = datetime.now(UTC)
    promote_stmt = text(
        """
        INSERT INTO registry.promoted_strategies (
            strategy_id, structure_hash, spec_json,
            promoted_at, promoted_by, validation_scope, origin
        ) VALUES (
            :strategy_id, :structure_hash, :spec_json,
            :promoted_at, :promoted_by, :validation_scope, :origin
        )
        ON CONFLICT (strategy_id) DO UPDATE SET
            spec_json = EXCLUDED.spec_json,
            promoted_at = EXCLUDED.promoted_at,
            validation_scope = EXCLUDED.validation_scope,
            origin = EXCLUDED.origin
        """
    )
    with engine.begin() as conn:
        conn.execute(
            promote_stmt,
            {
                "strategy_id": strategy_id,
                "structure_hash": f"hash_{strategy_id[:16]}",
                "spec_json": spec_json_str,
                "promoted_at": now,
                "promoted_by": promoted_by,
                "validation_scope": json.dumps(validation_scope),
                "origin": strat_origin,
            },
        )

    gate = PaperEnrollmentGate(engine)
    return gate.enroll_strategy(
        strategy_id=strategy_id,
        account_id=account_id,
        policy_config=policy_config,
        enrolled_by=promoted_by,
        origin=strat_origin,
    )


class PaperEnrollmentGate:
    """Enforces that only Phase-5-promoted strategies can be enrolled for paper trading."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def enroll_strategy(
        self,
        strategy_id: str,
        account_id: UUID,
        policy_config: FortressPolicyConfig,
        enrolled_by: str = "quantara_trade",
        *,
        origin: str | None = None,
        connection: Connection | None = None,
    ) -> EnrolledStrategy:
        """Enroll promoted strategy into paper trading execution."""
        if connection is not None:
            return self._enroll_with_connection(
                connection, strategy_id, account_id, policy_config, enrolled_by, origin=origin
            )
        with self._engine.begin() as conn:
            return self._enroll_with_connection(
                conn, strategy_id, account_id, policy_config, enrolled_by, origin=origin
            )

    def _enroll_with_connection(
        self,
        conn: Connection,
        strategy_id: str,
        account_id: UUID,
        policy_config: FortressPolicyConfig,
        enrolled_by: str,
        origin: str | None = None,
    ) -> EnrolledStrategy:
        # 1. Verify strategy is formally promoted or OOS_VALIDATED in registry
        promoted_query = text(
            """
            SELECT strategy_id, structure_hash, spec_json, origin
            FROM registry.promoted_strategies WHERE strategy_id = :strategy_id
            UNION
            SELECT strategy_id, NULL, NULL, 'production'
            FROM registry.strategy_state_transitions
            WHERE strategy_id = :strategy_id AND to_state IN ('OOS_VALIDATED', 'PROMOTED', 'PAPER')
            """
        )
        row = conn.execute(promoted_query, {"strategy_id": strategy_id}).fetchone()
        if not row:
            raise ValueError(
                f"Strategy '{strategy_id}' is not in registry.promoted_strategies or OOS_VALIDATED. "
                "Only Phase-5-promoted or OOS_VALIDATED strategies can enter paper trading."
            )

        row_struct_hash = row[1]
        row_spec_json = row[2]
        row_origin = row[3] if len(row) > 3 else None

        # Parse spec dictionary
        spec_dict: dict[str, Any] = {}
        if row_spec_json:
            spec_dict = json.loads(row_spec_json) if isinstance(row_spec_json, str) else dict(row_spec_json)

        strat_origin = classify_strategy_origin(
            strategy_id, origin or row_origin or spec_dict.get("origin")
        )

        # 2. Verify account exists in account_profiles or paper_accounts
        acc_query = text(
            """
            SELECT account_id, account_name, account_type FROM trading.account_profiles WHERE account_id = :account_id
            UNION
            SELECT account_id, account_name, account_type FROM trading.paper_accounts WHERE account_id = :account_id
            """
        )
        acc_row = conn.execute(acc_query, {"account_id": account_id}).fetchone()
        if not acc_row:
            raise ValueError(
                f"Target account '{account_id}' does not exist in account_profiles or paper_accounts."
            )

        acc_name = acc_row[1]

        # 2.1 Origin enforcement: non-production origins ONLY allowed in explicit test accounts
        if (
            strat_origin in ("test", "dogfood")
            and not is_explicit_test_account(acc_name, conn=conn)
            and not is_explicit_test_account(account_id, conn=conn)
        ):
            raise ValueError(
                f"Cannot enroll non-production strategy '{strategy_id}' (origin: '{strat_origin}') "
                f"into non-test account '{acc_name or account_id}'. "
                "Non-production origins may only be enrolled into explicit test accounts."
            )

        # 2.2 Deduplication: reject if structure_hash AND params_hash already exist in an enrolled strategy
        params = spec_dict.get("parameters", {}) if isinstance(spec_dict, dict) else {}
        cand_params_hash = compute_params_hash(params)
        cand_struct_hash = (
            row_struct_hash
            if row_struct_hash
            else (compute_structure_hash(spec_dict) if spec_dict else f"hash_{strategy_id[:16]}")
        )

        existing_enrolled_query = text(
            """
            SELECT e.strategy_id, p.structure_hash, p.spec_json
            FROM trading.enrolled_strategies e
            LEFT JOIN registry.promoted_strategies p ON e.strategy_id = p.strategy_id
            WHERE e.account_id = :account_id AND e.active = TRUE AND e.strategy_id != :strategy_id
            """
        )
        existing_rows = conn.execute(
            existing_enrolled_query,
            {"account_id": account_id, "strategy_id": strategy_id},
        ).fetchall()

        for er in existing_rows:
            enr_strat_id, enr_struct_hash, enr_spec_json = er[0], er[1], er[2]
            if enr_spec_json:
                enr_spec = json.loads(enr_spec_json) if isinstance(enr_spec_json, str) else dict(enr_spec_json)
                enr_params = enr_spec.get("parameters", {}) if isinstance(enr_spec, dict) else {}
                enr_params_hash = compute_params_hash(enr_params)
                computed_struct_hash = (
                    enr_struct_hash
                    if enr_struct_hash
                    else compute_structure_hash(enr_spec)
                )
                if cand_struct_hash == computed_struct_hash and cand_params_hash == enr_params_hash:
                    raise ValueError(
                        f"Duplicate strategy rejected: strategy '{strategy_id}' has identical "
                        f"structure_hash ({cand_struct_hash}) and params_hash ({cand_params_hash}) "
                        f"to already enrolled strategy '{enr_strat_id}' on account {account_id}."
                    )
            elif enr_struct_hash and enr_struct_hash == cand_struct_hash:
                raise ValueError(
                    f"Duplicate strategy rejected: strategy '{strategy_id}' has identical "
                    f"structure_hash ({cand_struct_hash}) to already enrolled strategy '{enr_strat_id}' on account {account_id}."
                )

        # 3. Serialize policy config
        config_dict = {
            k: str(v) if isinstance(v, Decimal) else v for k, v in asdict(policy_config).items()
        }
        enrollment_id = uuid4()
        now = datetime.now(UTC)

        insert_query = text(
            """
            INSERT INTO trading.enrolled_strategies (
                enrollment_id, strategy_id, account_id, policy_config,
                enrolled_by, enrolled_at, active, origin
            ) VALUES (
                :enrollment_id, :strategy_id, :account_id, :policy_config,
                :enrolled_by, :enrolled_at, TRUE, :origin
            )
            ON CONFLICT (strategy_id, account_id) DO UPDATE SET
                policy_config = EXCLUDED.policy_config,
                enrolled_by = EXCLUDED.enrolled_by,
                active = TRUE,
                origin = EXCLUDED.origin
            """
        )
        conn.execute(
            insert_query,
            {
                "enrollment_id": enrollment_id,
                "strategy_id": strategy_id,
                "account_id": account_id,
                "policy_config": json.dumps(config_dict),
                "enrolled_by": enrolled_by,
                "enrolled_at": now,
                "origin": strat_origin,
            },
        )

        return EnrolledStrategy(
            enrollment_id=enrollment_id,
            strategy_id=strategy_id,
            account_id=account_id,
            policy_config=policy_config,
            enrolled_by=enrolled_by,
            enrolled_at=now,
            active=True,
        )

    def bulk_enroll_strategies(
        self,
        strategy_ids: list[str],
        account_id: UUID,
        policy_config: FortressPolicyConfig,
        enrolled_by: str = "quantara_cio",
        *,
        founder_authorized: bool = False,
        authorization_reason: str = "",
        max_daily_enrollments: int = 5,
        connection: Connection | None = None,
    ) -> list[EnrolledStrategy]:
        """Bulk enroll strategies with mandatory founder authorization and daily per-account quota."""
        if not founder_authorized:
            raise PermissionError(
                "Bulk strategy enrollment requires explicit founder authorization (founder_authorized=True)."
            )
        if not authorization_reason or not authorization_reason.strip():
            raise ValueError(
                "Bulk strategy enrollment requires a documented authorization_reason."
            )

        def _do_bulk(conn: Connection) -> list[EnrolledStrategy]:
            since = datetime.now(UTC) - timedelta(days=1)
            count_query = text(
                """
                SELECT COUNT(*) FROM trading.enrolled_strategies
                WHERE account_id = :account_id AND enrolled_at >= :since
                """
            )
            current_daily = (
                conn.execute(count_query, {"account_id": account_id, "since": since}).scalar()
                or 0
            )
            if current_daily + len(strategy_ids) > max_daily_enrollments:
                raise ValueError(
                    f"Bulk enrollment exceeds daily cap of {max_daily_enrollments} for account {account_id}. "
                    f"Already enrolled in last 24h: {current_daily}, requested: {len(strategy_ids)}."
                )

            logger.info(
                "Founder authorized bulk enrollment: enrolled_by=%s reason=%r account_id=%s count=%d",
                enrolled_by,
                authorization_reason,
                account_id,
                len(strategy_ids),
            )

            results = []
            for sid in strategy_ids:
                enrolled = self._enroll_with_connection(
                    conn, sid, account_id, policy_config, enrolled_by
                )
                results.append(enrolled)
            return results

        if connection is not None:
            return _do_bulk(connection)
        with self._engine.begin() as conn:
            return _do_bulk(conn)

    def is_enrolled(
        self,
        strategy_id: str,
        account_id: UUID,
        *,
        connection: Connection | None = None,
    ) -> bool:
        """Check if strategy is currently enrolled and active for an account."""
        query = text(
            "SELECT 1 FROM trading.enrolled_strategies "
            "WHERE strategy_id = :strategy_id AND account_id = :account_id AND active = TRUE"
        )
        if connection is not None:
            return (
                connection.execute(
                    query, {"strategy_id": strategy_id, "account_id": account_id}
                ).fetchone()
                is not None
            )
        with self._engine.connect() as conn:
            return (
                conn.execute(
                    query, {"strategy_id": strategy_id, "account_id": account_id}
                ).fetchone()
                is not None
            )

    def suspend_strategy(
        self,
        strategy_id: str,
        account_id: UUID,
        reason: str,
        *,
        connection: Connection | None = None,
    ) -> None:
        """Suspend an enrolled strategy from paper execution (ADR-27)."""
        query = text(
            """
            UPDATE trading.enrolled_strategies
            SET active = FALSE
            WHERE strategy_id = :strategy_id AND account_id = :account_id
            """
        )
        params = {"strategy_id": strategy_id, "account_id": account_id}
        if connection is not None:
            connection.execute(query, params)
        else:
            with self._engine.begin() as conn:
                conn.execute(query, params)

    def reactivate_strategy(
        self,
        strategy_id: str,
        account_id: UUID,
        *,
        connection: Connection | None = None,
    ) -> None:
        """Reactivate a suspended strategy (Human founder authority only)."""
        query = text(
            """
            UPDATE trading.enrolled_strategies
            SET active = TRUE
            WHERE strategy_id = :strategy_id AND account_id = :account_id
            """
        )
        params = {"strategy_id": strategy_id, "account_id": account_id}
        if connection is not None:
            connection.execute(query, params)
        else:
            with self._engine.begin() as conn:
                conn.execute(query, params)
