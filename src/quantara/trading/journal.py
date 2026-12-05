"""Causal execution journaling and persistence in PostgreSQL (Phase 6 M6 / ADR-26)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, Engine, text

from quantara.cerberus.types import CerberusOrderRecord
from quantara.trading.accountability import (
    TradeDecisionRecord,
    normalize_exit_reason_code,
    resolve_governance_context,
)
from quantara.trading.types import (
    CausalExecutionRecord,
    PaperAccount,
    compute_evidence_grade,
)

__all__ = ["SQLAlchemyExecutionJournal"]


class SQLAlchemyExecutionJournal:
    """Manages transactional, causal execution logging into PostgreSQL trading schema."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def create_paper_account(
        self,
        account_id: UUID,
        account_name: str,
        initial_cash: Decimal,
        currency: str = "USD",
        *,
        connection: Connection | None = None,
    ) -> PaperAccount:
        """Provision a new paper trading account."""
        now = datetime.now(UTC)
        query = text(
            """
            INSERT INTO trading.paper_accounts (
                account_id, account_name, account_type, cash_balance, currency, created_at
            ) VALUES (
                :account_id, :account_name, 'PAPER', :cash_balance, :currency, :created_at
            )
            ON CONFLICT (account_name) DO UPDATE SET
                cash_balance = EXCLUDED.cash_balance
            RETURNING account_id, account_name, account_type, cash_balance, currency, created_at
            """
        )
        params = {
            "account_id": account_id,
            "account_name": account_name,
            "cash_balance": initial_cash,
            "currency": currency,
            "created_at": now,
        }

        def _exec(conn: Connection) -> PaperAccount:
            row = conn.execute(query, params).fetchone()
            assert row is not None
            conn.execute(
                text(
                    """
                    INSERT INTO trading.account_profiles (
                        account_id, account_name, account_type, broker_id,
                        currency, nominal_size, status
                    ) VALUES (
                        :account_id, :account_name, 'paper_research', 'simulated',
                        :currency, :cash_balance, 'active'
                    )
                    ON CONFLICT DO NOTHING
                    """
                ),
                params,
            )
            return PaperAccount(
                account_id=row[0],
                account_name=row[1],
                cash_balance=Decimal(str(row[3])),
                currency=row[4],
                account_type=row[2],
                created_at=row[5],
            )

        if connection is not None:
            return _exec(connection)
        with self._engine.begin() as conn:
            return _exec(conn)

    def get_paper_account(
        self, account_id: UUID, *, connection: Connection | None = None
    ) -> PaperAccount | None:
        """Fetch paper account details."""
        query = text(
            "SELECT account_id, account_name, account_type, cash_balance, currency, created_at "
            "FROM trading.paper_accounts WHERE account_id = :account_id"
        )

        def _exec(conn: Connection) -> PaperAccount | None:
            row = conn.execute(query, {"account_id": account_id}).fetchone()
            if not row:
                return None
            return PaperAccount(
                account_id=row[0],
                account_name=row[1],
                cash_balance=Decimal(str(row[3])),
                currency=row[4],
                account_type=row[2],
                created_at=row[5],
            )

        if connection is not None:
            return _exec(connection)
        with self._engine.connect() as conn:
            return _exec(conn)

    def update_paper_account_balance(
        self,
        account_id: UUID,
        cash_balance: Decimal,
        *,
        connection: Connection | None = None,
    ) -> None:
        """Update cash balance for a paper trading account."""
        query = text(
            "UPDATE trading.paper_accounts SET cash_balance = :cash_balance WHERE account_id = :account_id"
        )
        params = {
            "account_id": account_id,
            "cash_balance": cash_balance,
        }
        if connection is not None:
            connection.execute(query, params)
        else:
            with self._engine.begin() as conn:
                conn.execute(query, params)

    def record_order(
        self,
        order: CerberusOrderRecord,
        account_id: UUID,
        strategy_id: str,
        instrument_id: UUID,
        *,
        decision_reason: str | None = None,
        connection: Connection | None = None,
    ) -> None:
        """Persist new order into trading.active_orders."""
        query = text(
            """
            INSERT INTO trading.active_orders (
                order_id, idempotency_key, client_order_id, broker_order_id,
                strategy_id, account_id, instrument_id, side, order_type,
                quantity, limit_price, current_state, filled_quantity,
                avg_fill_price, total_fees, created_at, updated_at, decision_reason
            ) VALUES (
                :order_id, :idempotency_key, :client_order_id, :broker_order_id,
                :strategy_id, :account_id, :instrument_id, :side, :order_type,
                :quantity, :limit_price, :current_state, :filled_quantity,
                :avg_fill_price, :total_fees, :created_at, :updated_at, :decision_reason
            )
            """
        )
        now = datetime.now(UTC)
        params = {
            "order_id": order.order_id,
            "idempotency_key": order.idempotency_key,
            "client_order_id": order.client_order_id,
            "broker_order_id": order.broker_order_id,
            "strategy_id": strategy_id,
            "account_id": account_id,
            "instrument_id": instrument_id,
            "side": order.approved_intent.intent.side.value,
            "order_type": order.approved_intent.intent.order_type.value,
            "quantity": order.approved_intent.intent.quantity,
            "limit_price": order.approved_intent.intent.limit_price,
            "current_state": order.current_state.value,
            "filled_quantity": order.filled_quantity,
            "avg_fill_price": None,
            "total_fees": order.cumulative_fees,
            "created_at": now,
            "updated_at": now,
            "decision_reason": decision_reason,
        }

        if connection is not None:
            connection.execute(query, params)
        else:
            with self._engine.begin() as conn:
                conn.execute(query, params)

    def record_state_transition(
        self,
        order_id: UUID,
        from_state: str,
        to_state: str,
        reason: str,
        *,
        connection: Connection | None = None,
    ) -> None:
        """Append transition to trading.order_events and update active_orders."""
        event_id = uuid4()
        now = datetime.now(UTC)
        event_sql = text(
            """
            INSERT INTO trading.order_events (
                event_id, order_id, from_state, to_state, reason, event_timestamp
            ) VALUES (
                :event_id, :order_id, :from_state, :to_state, :reason, :event_timestamp
            )
            """
        )
        update_sql = text(
            """
            UPDATE trading.active_orders
            SET current_state = :to_state, updated_at = :updated_at
            WHERE order_id = :order_id
            """
        )

        def _exec(conn: Connection) -> None:
            conn.execute(
                event_sql,
                {
                    "event_id": event_id,
                    "order_id": order_id,
                    "from_state": from_state,
                    "to_state": to_state,
                    "reason": reason,
                    "event_timestamp": now,
                },
            )
            conn.execute(
                update_sql,
                {
                    "order_id": order_id,
                    "to_state": to_state,
                    "updated_at": now,
                },
            )

        if connection is not None:
            _exec(connection)
        else:
            with self._engine.begin() as conn:
                _exec(conn)

    def has_in_flight_orders(self, account_id: UUID, strategy_id: str) -> bool:
        """Check if any orders are in-flight in the database for account and strategy."""
        sql = text(
            """
            SELECT 1 FROM trading.active_orders
            WHERE account_id = :acc AND strategy_id = :strat
              AND current_state IN ('submitted', 'risk_validated')
            LIMIT 1;
            """
        )
        with self._engine.connect() as conn:
            return conn.execute(sql, {"acc": account_id, "strat": strategy_id}).scalar() is not None

    def cancel_stale_orders(
        self,
        account_id: UUID,
        strategy_id: str | None = None,
        max_age_seconds: int = 300,
        now: datetime | None = None,
    ) -> list[UUID]:
        """Find and cancel/expire stale unfilled or pending orders older than max_age_seconds."""
        from datetime import timedelta
        if now is None:
            now = datetime.now(UTC)
        cutoff = now - timedelta(seconds=max_age_seconds)

        find_sql = """
            SELECT order_id, current_state, filled_quantity, quantity
            FROM trading.active_orders
            WHERE account_id = :acc
              AND current_state IN ('submitted', 'risk_validated')
              AND created_at <= :cutoff
        """
        params: dict[str, Any] = {"acc": account_id, "cutoff": cutoff}
        if strategy_id:
            find_sql += " AND strategy_id = :strat"
            params["strat"] = strategy_id

        cancelled_ids: list[UUID] = []
        with self._engine.begin() as conn:
            rows = conn.execute(text(find_sql), params).fetchall()
            for r in rows:
                oid = r[0] if isinstance(r[0], UUID) else UUID(str(r[0]))
                state = r[1]
                filled_qty = r[2]
                target_state = "cancelled" if (filled_qty is None or filled_qty == Decimal("0")) else "partially_filled"
                reason = f"Paper order TTL expired after {max_age_seconds}s"
                self.record_state_transition(
                    order_id=oid,
                    from_state=state,
                    to_state=target_state,
                    reason=reason,
                    connection=conn,
                )
                cancelled_ids.append(oid)
        return cancelled_ids

    def record_execution(
        self,
        record: CausalExecutionRecord,
        *,
        connection: Connection | None = None,
    ) -> None:
        """Record fill event to trading.executions and update active_orders aggregates."""
        exec_sql = text(
            """
            INSERT INTO trading.executions (
                fill_id, order_id, client_order_id, broker_fill_id,
                market_state_id, feature_context_version, intent_id,
                risk_evaluation_id, reconciliation_id, fill_price,
                fill_quantity, fee, fee_currency, filled_at, recorded_at,
                realized_pnl, gross_pnl, execution_kind,
                data_mode, decision_bar_close_at, broker_tick_at,
                requested_quantity, fill_ratio, quote_timestamp, quote_source,
                entry_fee, exit_fee, slippage, net_pnl, evidence_grade,
                exit_reason_code, exit_reason_detail
            ) VALUES (
                :fill_id, :order_id, :client_order_id, :broker_fill_id,
                :market_state_id, :feature_context_version, :intent_id,
                :risk_evaluation_id, :reconciliation_id, :fill_price,
                :fill_quantity, :fee, :fee_currency, :filled_at, CURRENT_TIMESTAMP,
                :realized_pnl, :gross_pnl, :execution_kind,
                :data_mode, :decision_bar_close_at, :broker_tick_at,
                :requested_quantity, :fill_ratio, :quote_timestamp, :quote_source,
                :entry_fee, :exit_fee, :slippage, :net_pnl, :evidence_grade,
                :exit_reason_code, :exit_reason_detail
            )
            """
        )
        update_sql = text(
            """
            UPDATE trading.active_orders
            SET avg_fill_price = CASE 
                    WHEN COALESCE(filled_quantity, 0) + :fill_qty > 0 
                    THEN ((COALESCE(filled_quantity, 0) * COALESCE(avg_fill_price, 0)) + (:fill_qty * :fill_price)) / (COALESCE(filled_quantity, 0) + :fill_qty)
                    ELSE :fill_price
                END,
                filled_quantity = COALESCE(filled_quantity, 0) + :fill_qty,
                total_fees = COALESCE(total_fees, 0) + :fee,
                current_state = CASE 
                    WHEN COALESCE(filled_quantity, 0) + :fill_qty >= quantity THEN 'filled' 
                    ELSE 'partially_filled' 
                END,
                updated_at = :updated_at
            WHERE order_id = :order_id
            """
        )
        now = datetime.now(UTC)

        def _exec(conn: Connection) -> None:
            conn.execute(
                exec_sql,
                {
                    "fill_id": record.fill_id,
                    "order_id": record.order_id,
                    "client_order_id": record.client_order_id,
                    "broker_fill_id": record.broker_fill_id,
                    "market_state_id": record.market_state_id,
                    "feature_context_version": record.feature_context_version,
                    "intent_id": record.intent_id,
                    "risk_evaluation_id": record.risk_evaluation_id,
                    "reconciliation_id": record.reconciliation_id,
                    "fill_price": record.fill_price,
                    "fill_quantity": record.fill_quantity,
                    "fee": record.fee,
                    "fee_currency": record.fee_currency,
                    "filled_at": record.filled_at,
                    "realized_pnl": getattr(record, "realized_pnl", Decimal("0.0")),
                    "gross_pnl": getattr(record, "gross_pnl", Decimal("0.0")),
                    "execution_kind": getattr(record, "execution_kind", "ENTRY"),
                    "data_mode": getattr(record, "data_mode", "HISTORICAL_REPLAY"),
                    "decision_bar_close_at": getattr(record, "decision_bar_close_at", None),
                    "broker_tick_at": getattr(record, "broker_tick_at", None),
                    "requested_quantity": getattr(record, "requested_quantity", None)
                    or record.fill_quantity,
                    "fill_ratio": getattr(record, "fill_ratio", Decimal("1.0")),
                    "quote_timestamp": getattr(record, "quote_timestamp", None),
                    "quote_source": getattr(record, "quote_source", None),
                    "entry_fee": getattr(record, "entry_fee", Decimal("0.0")),
                    "exit_fee": getattr(record, "exit_fee", Decimal("0.0")),
                    "slippage": getattr(record, "slippage", Decimal("0.0")),
                    "net_pnl": (
                        record.net_pnl
                        if getattr(record, "net_pnl", None) is not None
                        else getattr(record, "realized_pnl", Decimal("0.0"))
                    ),
                    "evidence_grade": getattr(record, "evidence_grade", None)
                    or compute_evidence_grade(
                        data_mode=getattr(record, "data_mode", "HISTORICAL_REPLAY"),
                        fill_ratio=getattr(record, "fill_ratio", Decimal("1.0")),
                        filled_at=record.filled_at,
                    ),
                    "exit_reason_code": getattr(record, "exit_reason_code", None),
                    "exit_reason_detail": getattr(record, "exit_reason_detail", None),
                },
            )
            conn.execute(
                update_sql,
                {
                    "order_id": record.order_id,
                    "fill_qty": record.fill_quantity,
                    "fill_price": record.fill_price,
                    "fee": record.fee,
                    "updated_at": now,
                },
            )

        if connection is not None:
            _exec(connection)
        else:
            with self._engine.begin() as conn:
                _exec(conn)

    def record_reconciliation_event(
        self,
        order_id: UUID | None,
        client_order_id: str,
        discrepancy_type: str,
        resolved: bool,
        notes: str,
        *,
        connection: Connection | None = None,
    ) -> UUID:
        """Append reconciliation discrepancy pass into trading.reconciliation_events."""
        recon_id = uuid4()
        query = text(
            """
            INSERT INTO trading.reconciliation_events (
                reconciliation_id, order_id, client_order_id,
                discrepancy_type, resolved, resolution_notes, reconciled_at
            ) VALUES (
                :reconciliation_id, :order_id, :client_order_id,
                :discrepancy_type, :resolved, :resolution_notes, :reconciled_at
            )
            """
        )
        now = datetime.now(UTC)
        params = {
            "reconciliation_id": recon_id,
            "order_id": order_id,
            "client_order_id": client_order_id,
            "discrepancy_type": discrepancy_type[:64],
            "resolved": resolved,
            "resolution_notes": notes,
            "reconciled_at": now,
        }

        if connection is not None:
            connection.execute(query, params)
        else:
            with self._engine.begin() as conn:
                conn.execute(query, params)
        return recon_id

    def update_paper_position(
        self,
        account_id: UUID,
        instrument_id: UUID,
        symbol: str,
        quantity: Decimal,
        entry_price: Decimal,
        current_price: Decimal,
        unrealized_pnl: Decimal,
        *,
        connection: Connection | None = None,
    ) -> None:
        """Upsert current mark-to-market position in trading.paper_positions."""
        query = text(
            """
            INSERT INTO trading.paper_positions (
                position_id, account_id, instrument_id, symbol,
                quantity, entry_price, current_price, unrealized_pnl, updated_at
            ) VALUES (
                gen_random_uuid(), :account_id, :instrument_id, :symbol,
                :quantity, :entry_price, :current_price, :unrealized_pnl, :updated_at
            )
            ON CONFLICT (account_id, instrument_id) DO UPDATE SET
                quantity = EXCLUDED.quantity,
                entry_price = EXCLUDED.entry_price,
                current_price = EXCLUDED.current_price,
                unrealized_pnl = EXCLUDED.unrealized_pnl,
                updated_at = EXCLUDED.updated_at
            """
        )
        now = datetime.now(UTC)
        params = {
            "account_id": account_id,
            "instrument_id": instrument_id,
            "symbol": symbol,
            "quantity": quantity,
            "entry_price": entry_price,
            "current_price": current_price,
            "unrealized_pnl": unrealized_pnl,
            "updated_at": now,
        }
        if connection is not None:
            connection.execute(query, params)
        else:
            with self._engine.begin() as conn:
                conn.execute(query, params)

    def get_paper_position(
        self,
        account_id: UUID,
        symbol: str,
        *,
        connection: Connection | None = None,
    ) -> dict[str, Any] | None:
        """Fetch active paper position for an account and symbol."""
        query = text(
            """
            SELECT position_id, account_id, instrument_id, symbol,
                   quantity, entry_price, current_price, unrealized_pnl, updated_at
            FROM trading.paper_positions
            WHERE account_id = :account_id AND symbol = :symbol
            """
        )

        def _exec(conn: Connection) -> dict[str, Any] | None:
            row = conn.execute(query, {"account_id": account_id, "symbol": symbol}).fetchone()
            if not row:
                return None
            return {
                "position_id": row[0],
                "account_id": row[1],
                "instrument_id": row[2],
                "symbol": row[3],
                "quantity": Decimal(str(row[4])),
                "entry_price": Decimal(str(row[5])),
                "current_price": Decimal(str(row[6])),
                "unrealized_pnl": Decimal(str(row[7])),
                "updated_at": row[8],
            }

        if connection is not None:
            return _exec(connection)
        with self._engine.connect() as conn:
            return _exec(conn)

    def record_exit_lifecycle(
        self,
        *,
        order_id: UUID,
        idempotency_key: str,
        client_order_id: str,
        account_id: UUID,
        strategy_id: str,
        instrument_id: UUID,
        symbol: str,
        side: str,
        quantity: Decimal,
        fill_price: Decimal,
        fee: Decimal,
        fee_currency: str,
        gross_pnl: Decimal,
        realized_pnl: Decimal,
        execution_kind: str,
        filled_at: datetime,
        remaining_quantity: Decimal,
        remaining_entry_price: Decimal,
        remaining_unrealized_pnl: Decimal,
        new_cash_balance: Decimal,
        market_state_id: str = "exit_state",
        feature_context_version: str = "fc_v1",
        intent_id: UUID | None = None,
        risk_evaluation_id: UUID | None = None,
        decision_reason: str = "Automated SL/TP exit",
        data_mode: str = "HISTORICAL_REPLAY",
        decision_bar_close_at: datetime | None = None,
        broker_tick_at: datetime | None = None,
        entry_fee: Decimal = Decimal("0.0"),
        exit_fee: Decimal | None = None,
        slippage: Decimal = Decimal("0.0"),
        net_pnl: Decimal | None = None,
        requested_quantity: Decimal | None = None,
        fill_ratio: Decimal = Decimal("1.0"),
        quote_timestamp: datetime | None = None,
        quote_source: str | None = None,
        evidence_grade: str | None = None,
        exit_reason_code: str | None = None,
        exit_reason_detail: str | None = None,
        connection: Connection | None = None,
    ) -> tuple[UUID, UUID]:
        """Atomically record an exit order, order event, execution fill, position update, and account balance.

        Guarantees strict database atomicity and idempotency.
        """
        now = datetime.now(UTC)
        eff_intent_id = intent_id or uuid4()
        eff_risk_id = risk_evaluation_id or uuid4()
        fill_id = uuid4()
        broker_fill_id = f"bf_exit_{uuid4().hex[:12]}"
        broker_order_id = f"bo_exit_{uuid4().hex[:12]}"

        check_order_sql = text(
            """
            SELECT order_id FROM trading.active_orders 
            WHERE idempotency_key = :idempotency_key 
               OR (client_order_id = :client_order_id AND client_order_id IS NOT NULL)
            """
        )
        insert_order_sql = text(
            """
            INSERT INTO trading.active_orders (
                order_id, idempotency_key, client_order_id, broker_order_id,
                strategy_id, account_id, instrument_id, side, order_type,
                quantity, limit_price, current_state, filled_quantity,
                avg_fill_price, total_fees, created_at, updated_at, decision_reason
            ) VALUES (
                :order_id, :idempotency_key, :client_order_id, :broker_order_id,
                :strategy_id, :account_id, :instrument_id, :side, 'market',
                :quantity, NULL, 'filled', :quantity,
                :fill_price, :fee, :created_at, :updated_at, :decision_reason
            )
            ON CONFLICT (order_id) DO NOTHING
            """
        )
        insert_event_sql = text(
            """
            INSERT INTO trading.order_events (
                event_id, order_id, from_state, to_state, reason, event_timestamp
            ) VALUES (
                gen_random_uuid(), :order_id, 'created', 'filled', :reason, :event_timestamp
            )
            """
        )
        eff_exit_fee = exit_fee if exit_fee is not None else fee
        eff_net_pnl = (
            net_pnl if net_pnl is not None else (gross_pnl - entry_fee - eff_exit_fee)
        )
        eff_grade = evidence_grade or compute_evidence_grade(
            data_mode=data_mode,
            fill_ratio=fill_ratio,
            filled_at=filled_at,
        )
        insert_exec_sql = text(
            """
            INSERT INTO trading.executions (
                fill_id, order_id, client_order_id, broker_fill_id,
                market_state_id, feature_context_version, intent_id,
                risk_evaluation_id, reconciliation_id, fill_price,
                fill_quantity, fee, fee_currency, filled_at, recorded_at,
                realized_pnl, gross_pnl, execution_kind,
                data_mode, decision_bar_close_at, broker_tick_at,
                requested_quantity, fill_ratio, quote_timestamp, quote_source,
                entry_fee, exit_fee, slippage, net_pnl, evidence_grade,
                exit_reason_code, exit_reason_detail
            ) VALUES (
                :fill_id, :order_id, :client_order_id, :broker_fill_id,
                :market_state_id, :feature_context_version, :intent_id,
                :risk_evaluation_id, NULL, :fill_price,
                :fill_quantity, :fee, :fee_currency, :filled_at, :recorded_at,
                :realized_pnl, :gross_pnl, :execution_kind,
                :data_mode, :decision_bar_close_at, :broker_tick_at,
                :requested_quantity, :fill_ratio, :quote_timestamp, :quote_source,
                :entry_fee, :exit_fee, :slippage, :net_pnl, :evidence_grade,
                :exit_reason_code, :exit_reason_detail
            )
            ON CONFLICT (fill_id) DO NOTHING
            """
        )
        upsert_pos_sql = text(
            """
            INSERT INTO trading.paper_positions (
                position_id, account_id, instrument_id, symbol,
                quantity, entry_price, current_price, unrealized_pnl, updated_at
            ) VALUES (
                gen_random_uuid(), :account_id, :instrument_id, :symbol,
                :quantity, :entry_price, :current_price, :unrealized_pnl, :updated_at
            )
            ON CONFLICT (account_id, instrument_id) DO UPDATE SET
                quantity = EXCLUDED.quantity,
                entry_price = EXCLUDED.entry_price,
                current_price = EXCLUDED.current_price,
                unrealized_pnl = EXCLUDED.unrealized_pnl,
                updated_at = EXCLUDED.updated_at
            """
        )
        update_acct_sql = text(
            """
            UPDATE trading.paper_accounts
            SET cash_balance = :cash_balance
            WHERE account_id = :account_id
            """
        )

        def _exec_tx(conn: Connection) -> tuple[UUID, UUID]:
            # 1. Idempotency Check
            existing = conn.execute(
                check_order_sql,
                {"idempotency_key": idempotency_key, "client_order_id": client_order_id},
            ).fetchone()
            if existing:
                existing_order_id = existing[0]
                exec_row = conn.execute(
                    text("SELECT fill_id FROM trading.executions WHERE order_id = :order_id"),
                    {"order_id": existing_order_id},
                ).fetchone()
                existing_fill_id = exec_row[0] if exec_row else uuid4()
                return existing_order_id, existing_fill_id

            # 2. Insert parent order into active_orders
            conn.execute(
                insert_order_sql,
                {
                    "order_id": order_id,
                    "idempotency_key": idempotency_key,
                    "client_order_id": client_order_id,
                    "broker_order_id": broker_order_id,
                    "strategy_id": strategy_id,
                    "account_id": account_id,
                    "instrument_id": instrument_id,
                    "side": side.lower(),
                    "quantity": quantity,
                    "fill_price": fill_price,
                    "fee": fee,
                    "created_at": now,
                    "updated_at": now,
                    "decision_reason": decision_reason,
                },
            )

            # 3. Insert state event
            conn.execute(
                insert_event_sql,
                {
                    "order_id": order_id,
                    "reason": decision_reason,
                    "event_timestamp": now,
                },
            )

            # 4. Insert execution record
            conn.execute(
                insert_exec_sql,
                {
                    "fill_id": fill_id,
                    "order_id": order_id,
                    "client_order_id": client_order_id,
                    "broker_fill_id": broker_fill_id,
                    "market_state_id": market_state_id,
                    "feature_context_version": feature_context_version,
                    "intent_id": eff_intent_id,
                    "risk_evaluation_id": eff_risk_id,
                    "fill_price": fill_price,
                    "fill_quantity": quantity,
                    "fee": fee,
                    "fee_currency": fee_currency,
                    "filled_at": filled_at,
                    "recorded_at": now,
                    "realized_pnl": realized_pnl,
                    "gross_pnl": gross_pnl,
                    "execution_kind": execution_kind,
                    "data_mode": data_mode,
                    "decision_bar_close_at": decision_bar_close_at,
                    "broker_tick_at": broker_tick_at,
                    "requested_quantity": requested_quantity or quantity,
                    "fill_ratio": fill_ratio,
                    "quote_timestamp": quote_timestamp,
                    "quote_source": quote_source,
                    "entry_fee": entry_fee,
                    "exit_fee": eff_exit_fee,
                    "slippage": slippage,
                    "net_pnl": eff_net_pnl,
                    "evidence_grade": eff_grade,
                    "exit_reason_code": exit_reason_code
                    or normalize_exit_reason_code(execution_kind),
                    "exit_reason_detail": exit_reason_detail or decision_reason,
                },
            )

            # 5. Upsert position
            conn.execute(
                upsert_pos_sql,
                {
                    "account_id": account_id,
                    "instrument_id": instrument_id,
                    "symbol": symbol,
                    "quantity": remaining_quantity,
                    "entry_price": remaining_entry_price,
                    "current_price": fill_price,
                    "unrealized_pnl": remaining_unrealized_pnl,
                    "updated_at": now,
                },
            )

            # 6. Update account balance
            conn.execute(
                update_acct_sql,
                {
                    "account_id": account_id,
                    "cash_balance": new_cash_balance,
                },
            )

            return order_id, fill_id

        if connection is not None:
            return _exec_tx(connection)
        with self._engine.begin() as conn:
            return _exec_tx(conn)

    def get_governance_context(self, strategy_id: str, account_id: UUID) -> dict[str, Any]:
        """Fetch governance and evidence packet metadata for a strategy/account."""
        with self._engine.connect() as conn:
            return resolve_governance_context(
                conn, strategy_id=strategy_id, account_id=account_id
            )

    def record_trade_decision(
        self,
        record: TradeDecisionRecord,
        *,
        connection: Connection | None = None,
    ) -> None:
        """Persist immutable entry decision record into trading.trade_decisions."""
        sql = text(
            """
            INSERT INTO trading.trade_decisions (
                client_order_id, order_id, strategy_id, account_id, symbol, side,
                decision_bar_close_at, data_mode, decision_reason, canonical_json, decision_sha256
            ) VALUES (
                :client_order_id, :order_id, :strategy_id, :account_id, :symbol, :side,
                :decision_bar_close_at, :data_mode, :decision_reason,
                CAST(:canonical_json AS JSONB), :decision_sha256
            )
            ON CONFLICT (client_order_id) DO NOTHING
            """
        )
        params = {
            "client_order_id": record.client_order_id,
            "order_id": record.order_id,
            "strategy_id": record.strategy_id,
            "account_id": record.account_id,
            "symbol": record.symbol,
            "side": record.side,
            "decision_bar_close_at": record.decision_bar_close_at,
            "data_mode": record.data_mode,
            "decision_reason": record.decision_reason,
            "canonical_json": json.dumps(record.canonical_json, sort_keys=True, default=str),
            "decision_sha256": record.decision_sha256,
        }
        if connection is not None:
            connection.execute(sql, params)
        else:
            with self._engine.begin() as conn:
                conn.execute(sql, params)
