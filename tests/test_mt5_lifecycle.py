"""Offline closure authorization and broker-exit journal regression checks."""

import asyncio
import copy
import importlib
import json
from contextlib import contextmanager
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from quantara.control.audit import AtlasAuditLogger
from quantara.control.auth import AtlasRBACManager, AtlasRole, AtlasUser
from quantara.control.router import AtlasRouter
from quantara.control.store import AtlasOperationsStore, PositionRecord
from quantara.trading.persistence import PostgresStatePersistence


def position(ticket=10, volume="1"):
    return dict(
        ticket=ticket,
        identifier=ticket,
        symbol="EURUSD",
        type=0,
        volume=volume,
        price_open="1.1",
        price_current="1.2",
        profit="20",
    )


def deal(ticket=100, entry=1, volume="1"):
    return dict(
        ticket=ticket,
        position_id=10,
        order=30,
        entry=entry,
        volume=volume,
        profit="12",
        commission="-1",
        swap="-2",
        fee="-0.5",
        reason=5,
        comment="tp",
        price="1.2",
        time_msc=1700000000123,
    )


class JournalEngine:
    """Transactional SQL-boundary fake. No environment or external connections."""

    def __init__(self):
        self.checkpoints = {}
        self.fills = {}
        self.contexts = {}
        self.fail_write = False

    @contextmanager
    def begin(self):
        before = copy.deepcopy((self.checkpoints, self.fills, self.contexts))
        try:
            yield self
        except Exception:
            self.checkpoints, self.fills, self.contexts = before
            raise

    def execute(self, statement, params):
        sql = str(statement).strip()
        key = (params["account"], params.get("pid"))
        if sql.startswith("SELECT"):
            if "trading.mt5_order_context" in sql:
                return [
                    (order_id, context["strategy_id"], context["decision_reason"])
                    for (account, order_id), context in self.contexts.items()
                    if account == params["account"]
                ]
            return [
                (pid, snapshot)
                for (account, pid), snapshot in self.checkpoints.items()
                if account == params["account"]
            ]
        if "INSERT INTO trading.mt5_order_context" in sql:
            self.contexts.setdefault((params["account"], params["broker_order_id"]), dict(params))
        if "INSERT INTO trading.executions" in sql:
            assert "ON CONFLICT (broker_account, broker_fill_id)" in sql
            assert "recorded_at" in sql
            if self.fail_write:
                raise RuntimeError("database write failed")
            self.fills.setdefault((params["account"], params["deal_id"]), dict(params))
        elif sql.startswith("INSERT"):
            self.checkpoints.setdefault(key, json.loads(params["snapshot"]))
        elif sql.startswith("UPDATE"):
            self.checkpoints[key] = json.loads(params["snapshot"])
        elif sql.startswith("DELETE"):
            del self.checkpoints[key]
        else:
            raise AssertionError(sql)


def persistence(engine):
    obj = PostgresStatePersistence.__new__(PostgresStatePersistence)
    obj._engine = engine
    return obj


def router(role=AtlasRole.ADMIN):
    rbac = AtlasRBACManager()
    user = AtlasUser(uuid4(), "7", "operator", "Operator", role)
    rbac.register_user(user)
    adapter = type("Adapter", (), {})()
    adapter.fetch_positions_raw = AsyncMock(return_value=[position()])
    adapter.close_position = AsyncMock(return_value={"retcode": 10009})
    adapter.fetch_deals = AsyncMock(return_value=[])
    obj = AtlasRouter(rbac, AtlasAuditLogger(), AtlasOperationsStore(), adapter=adapter)
    return obj, user, adapter


@pytest.mark.parametrize("role", [AtlasRole.VIEWER, AtlasRole.TRADER])
def test_close_command_and_forged_callback_denied(role):
    obj, _, adapter = router(role)

    async def run():
        for response in (
            await obj.handle_message("7", "/close 10"),
            await obj.handle_callback("7", "cmd:do_close:10", "cb"),
            await obj.handle_message("7", "/flatten all"),
        ):
            assert "Access Denied" in response.text
        adapter.close_position.assert_not_awaited()
        adapter.fetch_positions_raw.assert_not_awaited()
        assert not obj.store.paused_scopes

    asyncio.run(run())


def test_close_scope_revocation_and_callback_dedup():
    obj, user, adapter = router()

    async def run():
        user.allowed_symbols = {"GBPUSD"}
        assert "BLOCKED" in (await obj.handle_message("7", "/close 10")).text
        adapter.close_position.assert_not_awaited()
        user.allowed_symbols = None
        await obj.handle_callback("7", "cmd:do_close:MT5-10", "once")
        await obj.handle_callback("7", "cmd:do_close:MT5-10", "once")
        assert adapter.close_position.await_count == 1
        obj.rbac.revoke_user("7")
        await obj.handle_callback("7", "cmd:do_close:10", "revoked")
        assert adapter.close_position.await_count == 1

    asyncio.run(run())


def test_flatten_pauses_before_io_and_reports_unknown_without_retry():
    obj, _, adapter = router()
    adapter.fetch_positions_raw.return_value = [position(), position(11)]

    async def close(ticket):
        assert "system" in obj.store.paused_scopes
        assert not obj.store.auto_accept_mode
        if ticket == 10:
            raise TimeoutError("unknown outcome")
        return {"retcode": 10010}

    adapter.close_position.side_effect = close
    response = asyncio.run(obj.handle_message("7", "/flatten all"))
    assert "UNKNOWN" in response.text and "partially closed" in response.text
    assert "remains open" in response.text
    assert adapter.close_position.await_count == 2
    assert "system" in obj.store.paused_scopes
    assert obj.audit_logger.get_entries()[0].result == "PARTIAL"


def test_flatten_failed_read_keeps_pause_and_existing_positions():
    obj, _, adapter = router()
    obj.store.positions["MT5-10"] = PositionRecord(
        "MT5-10",
        "EURUSD",
        "LONG",
        "ACC-VANTAGE",
        Decimal(1),
        Decimal(1),
        Decimal(1),
        Decimal(0),
        Decimal(1),
    )
    adapter.fetch_positions_raw.side_effect = RuntimeError("read failed")
    response = asyncio.run(obj.handle_message("7", "/flatten"))
    assert "no close orders sent" in response.text
    assert "MT5-10" in obj.store.positions
    assert "system" in obj.store.paused_scopes
    adapter.close_position.assert_not_awaited()


def test_position_buttons_authorized_and_rechecked():
    obj, user, adapter = router()

    async def run():
        response = await obj.handle_message("7", "/positions")
        button = response.reply_markup["inline_keyboard"][0][0]
        assert button["callback_data"] == "cmd:do_close:MT5-10"
        user.role = AtlasRole.VIEWER
        assert (await obj.handle_message("7", "/positions")).reply_markup is None
        await obj.handle_callback("7", "cmd:do_close:MT5-10", "forged")
        adapter.close_position.assert_not_awaited()

    asyncio.run(run())


def test_partial_exit_restart_dedup_and_realized_costs():
    engine = JournalEngine()
    adapter = type("Adapter", (), {})()
    adapter.fetch_deals = AsyncMock(return_value=[deal(90, 0), deal(100, 1, "0.4")])

    async def run():
        first = persistence(engine)
        result = await first.reconcile_mt5_positions(adapter, [position(volume="0.6")], "demo:1")
        assert result[0]["volume"] == "0.6"
        assert len(engine.fills) == 1
        fill = engine.fills[("demo:1", "100")]
        assert fill["net"] == Decimal("7.1")
        assert fill["fee"] == Decimal("2.1") and fill["swap"] == Decimal("-2.8")
        assert fill["volume"] == Decimal("0.4")
        assert fill["filled_at"].microsecond == 123000
        restarted = persistence(engine)
        await restarted.reconcile_mt5_positions(adapter, [position(volume="0.6")], "demo:1")
        assert len(engine.fills) == 1
        adapter.fetch_deals.return_value += [deal(101, 1, "0.6")]
        assert await restarted.reconcile_mt5_positions(adapter, [], "demo:1") == []
        assert len(engine.fills) == 2
        assert sum(f["net"] for f in engine.fills.values()) == Decimal("13.5")
        assert engine.checkpoints == {}

    asyncio.run(run())


def test_mt5_exit_includes_entry_strategy_and_broker_exit_reason():
    engine = JournalEngine()
    engine.contexts[("demo:1", 30)] = {
        "strategy_id": "ema-cross",
        "decision_reason": "Closed-bar EMA cross",
    }
    adapter = type("Adapter", (), {})()
    adapter.fetch_deals = AsyncMock(return_value=[deal(90, 0), deal(100, 1)])

    asyncio.run(persistence(engine).reconcile_mt5_positions(adapter, [position()], "demo:1"))

    exit_fill = engine.fills[("demo:1", "100")]
    assert exit_fill["entry_broker_order_id"] == 30
    assert engine.contexts[("demo:1", exit_fill["entry_broker_order_id"])] == {
        "strategy_id": "ema-cross",
        "decision_reason": "Closed-bar EMA cross",
    }
    assert exit_fill["broker_exit_reason"] == 5
    assert exit_fill["broker_comment"] == "tp"


def test_mt5_exit_is_not_attributed_when_position_has_multiple_entry_orders():
    engine = JournalEngine()
    engine.contexts[("demo:1", 30)] = {
        "strategy_id": "strategy-a",
        "decision_reason": "rule a",
    }
    engine.contexts[("demo:1", 31)] = {
        "strategy_id": "strategy-b",
        "decision_reason": "rule b",
    }
    first_entry = deal(90, 0, "0.5")
    first_entry["order"] = 30
    second_entry = deal(91, 0, "0.5")
    second_entry["order"] = 31
    adapter = type("Adapter", (), {})()
    adapter.fetch_deals = AsyncMock(return_value=[first_entry, second_entry, deal(100, 1)])

    asyncio.run(persistence(engine).reconcile_mt5_positions(adapter, [position()], "demo:1"))

    assert engine.fills[("demo:1", "100")]["entry_broker_order_id"] is None


@pytest.mark.parametrize("failure", ["history", "write", "empty"])
def test_reconciliation_retains_checkpoint_on_failures(failure):
    engine = JournalEngine()
    engine.checkpoints[("demo:1", 10)] = position()
    adapter = type("Adapter", (), {})()
    adapter.fetch_deals = AsyncMock(return_value=[deal(90, 0), deal()])
    if failure == "history":
        adapter.fetch_deals.side_effect = RuntimeError("history failed")
    elif failure == "write":
        engine.fail_write = True
    else:
        adapter.fetch_deals.return_value = []

    async def run():
        if failure == "empty":
            result = await persistence(engine).reconcile_mt5_positions(adapter, [], "demo:1")
            assert result == [position()]
        else:
            with pytest.raises(RuntimeError):
                await persistence(engine).reconcile_mt5_positions(adapter, [], "demo:1")
        assert engine.checkpoints[("demo:1", 10)] == position()
        assert not engine.fills

    asyncio.run(run())


def test_router_db_failure_does_not_erase_positions():
    obj, _, adapter = router()
    asyncio.run(obj.sync_broker_state())
    old = dict(obj.store.positions)
    obj.persistence = type("Persistence", (), {})()
    obj.persistence.reconcile_mt5_positions = AsyncMock(side_effect=RuntimeError("db failed"))
    adapter.fetch_positions_raw.return_value = []
    assert asyncio.run(obj.sync_broker_state()) is False
    assert obj.store.positions == old


def test_new_checkpoint_survives_history_failure_and_account_dedup_is_scoped():
    engine = JournalEngine()
    adapter = type("Adapter", (), {})()
    adapter.fetch_deals = AsyncMock(side_effect=RuntimeError("history failed"))

    async def run():
        with pytest.raises(RuntimeError):
            await persistence(engine).reconcile_mt5_positions(adapter, [position()], "demo:1")
        assert ("demo:1", 10) in engine.checkpoints
        adapter.fetch_deals.side_effect = None
        adapter.fetch_deals.return_value = [deal(90, 0), deal(), deal()]
        await persistence(engine).reconcile_mt5_positions(adapter, [], "demo:1")
        await persistence(engine).reconcile_mt5_positions(adapter, [position()], "demo:2")
        assert len(engine.fills) == 2

    asyncio.run(run())


def test_exit_migration_keeps_append_only_and_scoped_unique_constraint(monkeypatch):
    migration = importlib.import_module("quantara.migrations.versions.0008_mt5_exit_journal")
    statements = []
    monkeypatch.setattr(migration.op, "execute", statements.append)
    migration.upgrade()
    sql = "\n".join(statements)
    assert migration.down_revision == "0007_phase_6_trading_schema"
    assert "(broker_account, broker_fill_id) WHERE execution_kind = 'MT5_EXIT'" in sql
    assert "DROP TRIGGER" not in sql
    assert "executions_causality" in sql
    assert "CREATE TABLE trading.mt5_position_checkpoints" in sql
    statements.clear()
    migration.downgrade()
    assert "Cannot downgrade while MT5 exit journal contains records" in statements[0]


def test_exit_history_must_match_position_and_have_broker_costs():
    engine = JournalEngine()
    engine.checkpoints[("demo:1", 10)] = position()
    adapter = type("Adapter", (), {})()

    async def run():
        wrong = deal()
        wrong["position_id"] = 99
        adapter.fetch_deals = AsyncMock(return_value=[wrong])
        with pytest.raises(ValueError, match="another position"):
            await persistence(engine).reconcile_mt5_positions(adapter, [], "demo:1")
        missing_cost = deal()
        del missing_cost["commission"]
        adapter.fetch_deals.return_value = [missing_cost]
        with pytest.raises(KeyError):
            await persistence(engine).reconcile_mt5_positions(adapter, [], "demo:1")
        assert not engine.fills
        assert engine.checkpoints[("demo:1", 10)] == position()

    asyncio.run(run())


def test_failed_checkpoint_observation_can_be_recovered_after_broker_exit():
    engine = JournalEngine()
    adapter = type("Adapter", (), {})()
    adapter.fetch_deals = AsyncMock(return_value=[deal(90, 0), deal()])
    result = asyncio.run(
        persistence(engine).reconcile_mt5_positions(
            adapter, [], "demo:1", observed_positions=[position()]
        )
    )
    assert result == []
    assert len(engine.fills) == 1
    assert not engine.checkpoints
