"""PostgreSQL persistence layer for Atlas Trading Operations Console (Phase 7)."""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Engine, create_engine, text

from quantara.control.store import AccountProfile, PositionRecord, TradeRequestRecord

__all__ = ["PostgresStatePersistence"]

logger = logging.getLogger("quantara.trading.persistence")


class PostgresStatePersistence:
    """Manages transactional database persistence for paper execution state."""

    def __init__(self, db_url: str | None = None) -> None:
        url = db_url or os.environ.get("QUANTARA_DATABASE_URL")
        self._engine: Engine | None = None
        if url:
            try:
                self._engine = create_engine(url, pool_pre_ping=True)
                logger.info("PostgresStatePersistence connected to database.")
            except Exception as err:
                logger.warning("Failed to connect to database for persistence: %s", err)
                self._engine = None
        else:
            logger.info("No QUANTARA_DATABASE_URL provided; persistence running in memory.")

    @property
    def is_connected(self) -> bool:
        """Check if engine is active."""
        return self._engine is not None

    def load_accounts(self) -> dict[str, AccountProfile]:
        """Load paper accounts from PostgreSQL."""
        if not self._engine:
            return {}

        results: dict[str, AccountProfile] = {}
        try:
            with self._engine.connect() as conn:
                rows = conn.execute(
                    text(
                        "SELECT account_id, account_name, account_type, cash_balance, currency "
                        "FROM trading.paper_accounts "
                        "WHERE (account_purpose IS NULL OR account_purpose != 'test') "
                        "AND account_name NOT LIKE 'TEST_%' "
                        "AND account_name NOT LIKE 'test_%' "
                        "AND account_name NOT LIKE 'e2e_%' "
                        "AND account_name NOT LIKE 'risk_%' "
                        "AND account_name != 'DEBUG_ACC'"
                    )
                ).fetchall()
                for r in rows:
                    acc_id = str(r[0])
                    results[acc_id] = AccountProfile(
                        account_id=acc_id,
                        name=r[1],
                        environment=r[2],
                        balance=Decimal(str(r[3])),
                        equity=Decimal(str(r[3])),
                        margin_available=Decimal(str(r[3])),
                        currency=r[4],
                    )
        except Exception as err:
            logger.warning("Error loading accounts from PostgreSQL: %s", err)
        return results

    def load_positions(self) -> dict[str, PositionRecord]:
        """Load open positions from PostgreSQL."""
        if not self._engine:
            return {}

        results: dict[str, PositionRecord] = {}
        try:
            with self._engine.connect() as conn:
                rows = conn.execute(
                    text(
                        "SELECT pp.position_id, pp.symbol, pp.quantity, pp.entry_price, pp.current_price, "
                        "pp.unrealized_pnl, pp.account_id FROM trading.paper_positions pp "
                        "JOIN trading.paper_accounts pa ON pp.account_id = pa.account_id "
                        "WHERE (pa.account_purpose IS NULL OR pa.account_purpose != 'test') "
                        "AND pa.account_name NOT LIKE 'TEST_%' "
                        "AND pa.account_name NOT LIKE 'test_%' "
                        "AND pa.account_name NOT LIKE 'e2e_%' "
                        "AND pa.account_name NOT LIKE 'risk_%' "
                        "AND pa.account_name != 'DEBUG_ACC'"
                    )
                ).fetchall()
                for r in rows:
                    pos_id = str(r[0])
                    results[pos_id] = PositionRecord(
                        position_id=pos_id,
                        symbol=r[1],
                        side="LONG" if Decimal(str(r[2])) >= 0 else "SHORT",
                        account=str(r[6]),
                        quantity=abs(Decimal(str(r[2]))),
                        entry_price=Decimal(str(r[3])),
                        mark_price=Decimal(str(r[4])),
                        unrealized_pnl=Decimal(str(r[5])),
                        leverage=Decimal("3.0"),
                        risk_status="NORMAL",
                    )
        except Exception as err:
            logger.warning("Error loading positions from PostgreSQL: %s", err)
        return results

    def load_closed_trades(
        self, broker_account: str | None = None, limit: int = 200
    ) -> list[dict[str, Any]]:
        """Load closed trade executions for performance reporting."""
        if not self._engine:
            return []
        try:
            with self._engine.connect() as conn:
                query = (
                    "SELECT broker_fill_id, broker_position_id, fill_quantity, fill_price, "
                    "gross_pnl, fee, swap, realized_pnl, filled_at, client_order_id, broker_account "
                    "FROM trading.executions "
                    "WHERE execution_kind = 'MT5_EXIT' "
                )
                params: dict[str, Any] = {"limit": limit}
                if broker_account:
                    query += "AND broker_account = :account "
                    params["account"] = broker_account
                query += "ORDER BY filled_at DESC LIMIT :limit"

                rows = conn.execute(text(query), params).mappings().fetchall()
                trades = []
                for r in reversed(rows):
                    trades.append(
                        {
                            "ticket": int(r["broker_position_id"] or 0),
                            "symbol": "MT5",
                            "volume": str(r["fill_quantity"]),
                            "exit_price": str(r["fill_price"]),
                            "gross_pnl": str(r["gross_pnl"] or "0.00"),
                            "realized_pnl": str(r["realized_pnl"] or "0.00"),
                            "net_pnl": str(r["realized_pnl"] or "0.00"),
                            "fee_total": str(r["fee"] or "0.00"),
                            "closed_at": r["filled_at"],
                        }
                    )
                return trades
        except Exception as err:
            logger.warning("Error loading closed trades from PostgreSQL: %s", err)
            return []

    def load_trade_journal(
        self, window_start: datetime, window_end: datetime
    ) -> dict[str, list[dict[str, Any]]]:
        """Load executions and their order/reconciliation events in a 24-hour window."""
        for field_name, value in (
            ("window_start", window_start),
            ("window_end", window_end),
        ):
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{field_name} must be timezone-aware")
        if window_start >= window_end:
            raise ValueError("window_end must be after window_start")
        if self._engine is None:
            raise RuntimeError("Execution journal export requires durable PostgreSQL persistence")

        params = {
            "window_start": window_start.astimezone(UTC),
            "window_end": window_end.astimezone(UTC),
        }
        execution_query = text("""
            SELECT e.*, COALESCE(context.strategy_id, o.strategy_id) AS strategy_id,
                   o.instrument_id, o.side, o.order_type,
                   COALESCE(context.decision_reason, o.decision_reason) AS decision_reason
            FROM trading.executions AS e
            LEFT JOIN trading.active_orders AS o ON e.order_id = o.order_id
            LEFT JOIN trading.mt5_order_context AS context
                ON context.broker_account = e.broker_account
                AND context.broker_order_id = e.entry_broker_order_id
            WHERE (
                (e.recorded_at >= :window_start AND e.recorded_at < :window_end)
                OR (
                    e.recorded_at IS NULL
                    AND e.filled_at >= :window_start AND e.filled_at < :window_end
                )
            )
            ORDER BY COALESCE(e.recorded_at, e.filled_at), e.fill_id
        """)
        order_event_query = text("""
            SELECT journal_event.*, order_row.client_order_id, order_row.strategy_id,
                   order_row.instrument_id, order_row.side, order_row.order_type,
                   order_row.decision_reason
            FROM trading.order_events AS journal_event
            JOIN trading.active_orders AS order_row
                ON journal_event.order_id = order_row.order_id
            WHERE journal_event.event_timestamp >= :window_start
              AND journal_event.event_timestamp < :window_end
            ORDER BY journal_event.event_timestamp, journal_event.event_id
        """)
        reconciliation_query = text("""
            SELECT journal_event.*, order_row.client_order_id, order_row.strategy_id,
                   order_row.instrument_id, order_row.side, order_row.order_type,
                   order_row.decision_reason
            FROM trading.reconciliation_events AS journal_event
            LEFT JOIN trading.active_orders AS order_row
                ON journal_event.order_id = order_row.order_id
            WHERE journal_event.reconciled_at >= :window_start
              AND journal_event.reconciled_at < :window_end
            ORDER BY journal_event.reconciled_at, journal_event.reconciliation_id
        """)
        with self._engine.connect() as conn:
            return {
                "executions": [
                    dict(row) for row in conn.execute(execution_query, params).mappings().fetchall()
                ],
                "order_events": [
                    dict(row)
                    for row in conn.execute(order_event_query, params).mappings().fetchall()
                ],
                "reconciliation_events": [
                    dict(row)
                    for row in conn.execute(reconciliation_query, params).mappings().fetchall()
                ],
            }

    def load_historical_executions(
        self, window_start: datetime, window_end: datetime
    ) -> list[dict[str, Any]]:
        """Load minimal realized outcomes for historical cohort analysis."""
        for field_name, value in (
            ("window_start", window_start),
            ("window_end", window_end),
        ):
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{field_name} must be timezone-aware")
        if window_start >= window_end:
            raise ValueError("window_end must be after window_start")
        if self._engine is None:
            raise RuntimeError(
                "Historical journal analysis requires durable PostgreSQL persistence"
            )
        query = text("""
            WITH closed_positions AS (
                SELECT DISTINCT execution.broker_account, execution.broker_position_id
                FROM trading.executions AS execution
                WHERE execution.execution_kind = 'MT5_EXIT'
                  AND COALESCE(execution.recorded_at, execution.filled_at) >= :window_start
                  AND COALESCE(execution.recorded_at, execution.filled_at) < :window_end
                  AND NOT EXISTS (
                      SELECT 1
                      FROM trading.mt5_position_checkpoints AS checkpoint
                      WHERE checkpoint.broker_account = execution.broker_account
                        AND checkpoint.position_id = execution.broker_position_id
                  )
            )
            SELECT context.strategy_id, context.symbol, context.side,
                   execution.broker_account, execution.fee_currency,
                   SUM(execution.realized_pnl) AS realized_pnl
            FROM closed_positions AS closed
            JOIN trading.executions AS execution
              ON execution.broker_account = closed.broker_account
             AND execution.broker_position_id = closed.broker_position_id
             AND execution.execution_kind = 'MT5_EXIT'
            JOIN trading.mt5_order_context AS context
              ON context.broker_account = execution.broker_account
             AND context.broker_order_id = execution.entry_broker_order_id
            GROUP BY context.strategy_id, context.symbol, context.side,
                     execution.broker_account, execution.fee_currency,
                     execution.broker_position_id
        """)
        params = {
            "window_start": window_start.astimezone(UTC),
            "window_end": window_end.astimezone(UTC),
        }
        with self._engine.connect() as conn:
            return [dict(row) for row in conn.execute(query, params).mappings().fetchall()]

    def persist_mt5_order_context(
        self,
        *,
        broker_account: str,
        broker_order_id: str,
        client_order_id: str,
        strategy_id: str,
        symbol: str,
        side: str,
        decision_reason: str | None,
    ) -> None:
        """Persist strategy context for matching later broker deals to this entry."""
        order_id = broker_order_id.removeprefix("mt5_ticket_")
        if (
            not broker_account
            or not order_id.isdigit()
            or int(order_id) <= 0
            or not client_order_id
            or not strategy_id
            or not symbol
            or not side
        ):
            raise ValueError("Invalid MT5 order context")
        if self._engine is None:
            raise RuntimeError("MT5 order attribution requires durable persistence")
        with self._engine.begin() as conn:
            conn.execute(
                text("""
                    INSERT INTO trading.mt5_order_context (
                        broker_account, broker_order_id, client_order_id,
                        strategy_id, symbol, side, decision_reason
                    ) VALUES (
                        :account, :broker_order_id, :client_order_id,
                        :strategy_id, :symbol, :side, :decision_reason
                    ) ON CONFLICT (broker_account, broker_order_id) DO NOTHING
                """),
                {
                    "account": broker_account,
                    "broker_order_id": int(order_id),
                    "client_order_id": client_order_id,
                    "strategy_id": strategy_id,
                    "symbol": symbol,
                    "side": side,
                    "decision_reason": decision_reason,
                },
            )

    def close(self) -> None:
        """Dispose the PostgreSQL connection pool."""
        if self._engine is not None:
            self._engine.dispose()

    def persist_execution(
        self,
        req: TradeRequestRecord,
        execution_id: str,
        pos_id: str,
        account_id: UUID | None = None,
        instrument_id: UUID | None = None,
    ) -> None:
        """Atomically persist approved order and open position to PostgreSQL."""
        if not self._engine:
            return

        acc_uuid = account_id or uuid4()
        inst_uuid = instrument_id or uuid4()
        order_uuid = uuid4()
        fill_uuid = uuid4()
        now = datetime.now(UTC)

        order_sql = text(
            """
            INSERT INTO trading.active_orders (
                order_id, idempotency_key, client_order_id, broker_order_id,
                strategy_id, account_id, instrument_id, side, order_type,
                quantity, limit_price, current_state, filled_quantity,
                avg_fill_price, total_fees, decision_reason, created_at, updated_at
            ) VALUES (
                :order_id, :idempotency_key, :client_order_id, :broker_order_id,
                :strategy_id, :account_id, :instrument_id, :side, :order_type,
                :quantity, :limit_price, 'FILLED', :filled_quantity,
                :avg_fill_price, :total_fees, :decision_reason, :created_at, :updated_at
            )
            ON CONFLICT (idempotency_key) DO NOTHING
            """
        )

        pos_sql = text(
            """
            INSERT INTO trading.paper_positions (
                position_id, account_id, instrument_id, symbol,
                quantity, entry_price, current_price, unrealized_pnl, updated_at
            ) VALUES (
                :pos_id, :account_id, :instrument_id, :symbol,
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

        exec_sql = text(
            """
            INSERT INTO trading.executions (
                fill_id, order_id, client_order_id, broker_fill_id,
                market_state_id, feature_context_version, intent_id,
                risk_evaluation_id, reconciliation_id, fill_price,
                fill_quantity, fee, fee_currency, filled_at, recorded_at
            ) VALUES (
                :fill_id, :order_id, :client_order_id, :broker_fill_id,
                :market_state_id, :feature_context_version, :intent_id,
                :risk_evaluation_id, :reconciliation_id, :fill_price,
                :fill_quantity, :fee, :fee_currency, :filled_at, CURRENT_TIMESTAMP
            )
            """
        )

        acc_sql = text(
            """
            INSERT INTO trading.paper_accounts (
                account_id, account_name, account_type, cash_balance, currency
            ) VALUES (
                :account_id, 'Vantage Markets MT5 (10000000)', 'PAPER', 858.45, 'USD'
            )
            ON CONFLICT (account_id) DO NOTHING
            """
        )

        try:
            with self._engine.begin() as conn:
                conn.execute(acc_sql, {"account_id": acc_uuid})
                conn.execute(
                    order_sql,
                    {
                        "order_id": order_uuid,
                        "idempotency_key": req.idempotency_key,
                        "client_order_id": execution_id,
                        "broker_order_id": f"SIM-{execution_id}",
                        "strategy_id": req.requester_name,
                        "account_id": acc_uuid,
                        "instrument_id": inst_uuid,
                        "side": req.side,
                        "order_type": req.order_type,
                        "quantity": req.quantity,
                        "limit_price": req.requested_price,
                        "filled_quantity": req.quantity,
                        "avg_fill_price": req.requested_price,
                        "total_fees": Decimal("0.00"),
                        "decision_reason": req.decision_reason,
                        "created_at": now,
                        "updated_at": now,
                    },
                )
                conn.execute(
                    pos_sql,
                    {
                        "pos_id": UUID(pos_id.replace("POS-", "").ljust(32, "0")[:32])
                        if "-" not in pos_id
                        else uuid4(),
                        "account_id": acc_uuid,
                        "instrument_id": inst_uuid,
                        "symbol": req.symbol,
                        "quantity": req.quantity if req.side == "LONG" else -req.quantity,
                        "entry_price": req.requested_price,
                        "current_price": req.requested_price,
                        "unrealized_pnl": Decimal("0.00"),
                        "updated_at": now,
                    },
                )
                conn.execute(
                    exec_sql,
                    {
                        "fill_id": fill_uuid,
                        "order_id": order_uuid,
                        "client_order_id": execution_id,
                        "broker_fill_id": f"FILL-{execution_id}",
                        "market_state_id": uuid4(),
                        "feature_context_version": "v1.0",
                        "intent_id": uuid4(),
                        "risk_evaluation_id": uuid4(),
                        "reconciliation_id": uuid4(),
                        "fill_price": req.requested_price,
                        "fill_quantity": req.quantity,
                        "fee": Decimal("0.00"),
                        "fee_currency": "USD",
                        "filled_at": now,
                    },
                )
            logger.info("Persisted execution %s for %s to PostgreSQL", execution_id, req.symbol)
        except Exception as err:
            logger.warning("Error persisting execution to PostgreSQL: %s", err)

    def update_positions_mtm(self, positions: dict[str, PositionRecord]) -> None:
        """Update mark-to-market valuations in PostgreSQL."""
        if not self._engine or not positions:
            return

        sql = text(
            """
            UPDATE trading.paper_positions
            SET current_price = :mark_price,
                unrealized_pnl = :unrealized_pnl,
                updated_at = :now
            WHERE symbol = :symbol
            """
        )
        now = datetime.now(UTC)
        try:
            with self._engine.begin() as conn:
                for pos in positions.values():
                    conn.execute(
                        sql,
                        {
                            "mark_price": pos.mark_price,
                            "unrealized_pnl": pos.unrealized_pnl,
                            "now": now,
                            "symbol": pos.symbol,
                        },
                    )
        except Exception as err:
            logger.warning("Error updating position MTM in PostgreSQL: %s", err)

    async def reconcile_mt5_positions(
        self,
        adapter: Any,
        positions: list[dict[str, Any]],
        broker_account: str,
        currency: str = "USD",
        observed_positions: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Journal actual exit deals before advancing durable position checkpoints.

        Exceptions intentionally propagate: callers must retain their previous view.
        The account key must identify one broker server/login and remain stable.
        """
        if self._engine is None:
            raise RuntimeError("MT5 exit reconciliation requires durable persistence")
        if not broker_account:
            raise ValueError("A stable MT5 broker account identity is required")
        current = {int(p.get("identifier", p["ticket"])): p for p in positions}
        if len(current) != len(positions) or any(pid <= 0 for pid in current):
            raise ValueError("Invalid or duplicate MT5 position identities")
        with self._engine.begin() as conn:
            previous = {
                int(row[0]): row[1]
                for row in conn.execute(
                    text(
                        "SELECT position_id, snapshot FROM trading.mt5_position_checkpoints "
                        "WHERE broker_account = :account"
                    ),
                    {"account": broker_account},
                )
            }
            for position in observed_positions or []:
                pid = int(position.get("identifier", position["ticket"]))
                previous.setdefault(pid, position)
            # Checkpoint newly observed positions before any fallible history read.
            for pid, position in (previous | current).items():
                conn.execute(
                    text(
                        "INSERT INTO trading.mt5_position_checkpoints "
                        "(broker_account, position_id, snapshot) "
                        "VALUES (:account, :pid, CAST(:snapshot AS JSONB)) "
                        "ON CONFLICT (broker_account, position_id) DO NOTHING"
                    ),
                    {
                        "account": broker_account,
                        "pid": pid,
                        "snapshot": json.dumps(position, default=str),
                    },
                )

        retained = dict(current)
        fills: list[dict[str, Any]] = []
        closed: list[int] = []
        for pid, position in (previous | current).items():
            deals = await adapter.fetch_deals(pid)
            if not isinstance(deals, list):
                raise ValueError("Invalid MT5 deal history response")
            entered = Decimal(0)
            exited = Decimal(0)
            entry_fees = Decimal(0)
            entry_swap = Decimal(0)
            entry_order_ids: set[int] = set()
            seen: set[int] = set()
            for deal in sorted(deals, key=lambda d: (int(d["time_msc"]), int(d["ticket"]))):
                if int(deal["position_id"]) != pid:
                    raise ValueError("MT5 deal belongs to another position")
                deal_id = int(deal["ticket"])
                if deal_id in seen:
                    continue
                seen.add(deal_id)
                entry = int(deal["entry"])
                volume = Decimal(str(deal["volume"]))
                if not volume.is_finite() or volume < 0:
                    raise ValueError("Invalid MT5 deal volume")
                if entry == 0:
                    entered += volume
                    entry_order_ids.add(int(deal["order"]))
                    costs = [Decimal(str(deal[k])) for k in ("commission", "fee", "swap")]
                    if not all(c.is_finite() for c in costs):
                        raise ValueError("Non-finite MT5 entry costs")
                    entry_fees += costs[0] + costs[1]
                    entry_swap += costs[2]
                    continue
                if entry not in (1, 3):
                    raise ValueError("MT5 reversal history requires explicit reconciliation")
                gross, commission, swap, fee, price = (
                    Decimal(str(deal[key]))
                    for key in ("profit", "commission", "swap", "fee", "price")
                )
                if not all(v.is_finite() for v in (gross, commission, swap, fee, price)):
                    raise ValueError("Non-finite MT5 exit values")
                remaining = entered - exited
                if remaining <= 0 or volume > remaining:
                    raise ValueError("Incomplete or inconsistent MT5 opening history")
                # Allocate opening charges once, proportionally as inventory closes.
                allocated_fee = entry_fees * volume / remaining
                allocated_swap = entry_swap * volume / remaining
                entry_fees -= allocated_fee
                entry_swap -= allocated_swap
                fee += allocated_fee
                swap += allocated_swap
                exited += volume
                entry_order_id = next(iter(entry_order_ids)) if len(entry_order_ids) == 1 else None
                fills.append(
                    {
                        "fill_id": uuid4(),
                        "account": broker_account,
                        "pid": pid,
                        "client_order_id": f"MT5-{deal['order']}",
                        "broker_order_id": int(deal["order"]),
                        "entry_broker_order_id": entry_order_id,
                        "broker_exit_reason": (
                            int(deal["reason"]) if deal.get("reason") is not None else None
                        ),
                        "broker_comment": str(deal.get("comment") or ""),
                        "deal_id": str(deal_id),
                        "price": price,
                        "volume": volume,
                        "fee": -(commission + fee),
                        "swap": swap,
                        "gross": gross,
                        "net": gross + commission + swap + fee,
                        "currency": currency,
                        "filled_at": datetime.fromtimestamp(int(deal["time_msc"]) / 1000, tz=UTC),
                    }
                )
            if pid not in current:
                if entered > 0 and exited == entered:
                    closed.append(pid)
                else:
                    # Absence from a positions response alone is never an exit fill.
                    retained[pid] = position

        with self._engine.begin() as conn:
            for fill in fills:
                conn.execute(
                    text("""
                    INSERT INTO trading.executions (
                        fill_id, client_order_id, broker_fill_id, broker_account,
                        broker_position_id, execution_kind, fill_price, fill_quantity,
                        fee, fee_currency, swap, gross_pnl, realized_pnl, filled_at,
                        recorded_at, broker_order_id, entry_broker_order_id,
                        broker_exit_reason, broker_comment
                    ) VALUES (
                        :fill_id, :client_order_id, :deal_id, :account,
                        :pid, 'MT5_EXIT', :price, :volume,
                        :fee, :currency, :swap, :gross, :net, :filled_at,
                        CURRENT_TIMESTAMP, :broker_order_id, :entry_broker_order_id,
                        :broker_exit_reason, :broker_comment
                    ) ON CONFLICT (broker_account, broker_fill_id)
                        WHERE execution_kind = 'MT5_EXIT' DO NOTHING
                """),
                    fill,
                )
            for pid, position in retained.items():
                conn.execute(
                    text(
                        "UPDATE trading.mt5_position_checkpoints "
                        "SET snapshot = CAST(:snapshot AS JSONB) "
                        "WHERE broker_account = :account AND position_id = :pid"
                    ),
                    {
                        "account": broker_account,
                        "pid": pid,
                        "snapshot": json.dumps(position, default=str),
                    },
                )
            for pid in closed:
                conn.execute(
                    text(
                        "DELETE FROM trading.mt5_position_checkpoints "
                        "WHERE broker_account = :account AND position_id = :pid"
                    ),
                    {"account": broker_account, "pid": pid},
                )
        return list(retained.values())
