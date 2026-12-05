from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text


def test_migration_history_has_one_explicit_mt5_lifecycle_head() -> None:
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))

    assert scripts.get_heads() == ["0023_phase1_trade_decisions_and_exits"]
    baseline = scripts.get_revision("0001_data_foundation")
    assert baseline is not None
    assert baseline.down_revision is None
    phase_3b = scripts.get_revision("0002_phase_3b_market_catalog")
    assert phase_3b is not None
    assert phase_3b.down_revision == "0001_data_foundation"
    phase_3f = scripts.get_revision("0003_phase_3f_quality_severity")
    assert phase_3f is not None
    assert phase_3f.down_revision == "0002_phase_3b_market_catalog"
    phase_4 = scripts.get_revision("0005_phase_4_research_isolation")
    assert phase_4 is not None
    assert phase_4.down_revision == "0004_phase_4_experiment_metrics"
    phase_5 = scripts.get_revision("0006_phase_5_registry_schema")
    assert phase_5 is not None
    assert phase_5.down_revision == "0005_phase_4_research_isolation"
    phase_6 = scripts.get_revision("0007_phase_6_trading_schema")
    assert phase_6 is not None
    assert phase_6.down_revision == "0006_phase_5_registry_schema"
    lifecycle = scripts.get_revision("0008_mt5_exit_journal")
    assert lifecycle is not None
    assert lifecycle.down_revision == phase_6.revision
    phase_9 = scripts.get_revision("0009_alpha_factory_lineage_and_evidence")
    assert phase_9 is not None
    assert phase_9.down_revision == lifecycle.revision
    recorded_at = scripts.get_revision("0010_execution_recorded_at")
    assert recorded_at is not None
    assert recorded_at.down_revision == phase_9.revision
    decision_reason = scripts.get_revision("0011_order_decision_reason")
    assert decision_reason is not None
    assert decision_reason.down_revision == recorded_at.revision
    mt5_attribution = scripts.get_revision("0012_mt5_trade_attribution")
    assert mt5_attribution is not None
    assert mt5_attribution.down_revision == decision_reason.revision
    durability = scripts.get_revision("0013_alpha_factory_worker_durability")
    assert durability is not None
    assert durability.down_revision == mt5_attribution.revision
    dual_track = scripts.get_revision("0014_dual_track_accounts")
    assert dual_track is not None
    assert dual_track.down_revision == durability.revision
    enrollment_fk = scripts.get_revision("0015_dual_track_strategy_enrollment")
    assert enrollment_fk is not None
    assert enrollment_fk.down_revision == dual_track.revision
    freshness = scripts.get_revision("0020_execution_data_mode_and_freshness")
    assert freshness is not None
    assert freshness.down_revision == "0019_account_purpose_and_strict_origin"
    skb_trust = scripts.get_revision("0021_skb_integrity_and_trust_flags")
    assert skb_trust is not None
    assert skb_trust.down_revision == "0020_execution_data_mode_and_freshness"


def test_mt5_exit_schema_on_dedicated_postgres(postgres_engine) -> None:
    inspector = inspect(postgres_engine)
    columns = {c["name"] for c in inspector.get_columns("executions", schema="trading")}
    assert {"broker_account", "broker_position_id", "realized_pnl", "gross_pnl", "swap", "data_mode", "decision_bar_close_at", "broker_tick_at"} <= columns
    assert inspector.has_table("mt5_position_checkpoints", schema="trading")
    with postgres_engine.connect() as conn:
        definition = conn.execute(
            text(
                "SELECT indexdef FROM pg_indexes WHERE schemaname='trading' "
                "AND indexname='uq_mt5_exit_deal'"
            )
        ).scalar_one()
    assert "UNIQUE INDEX" in definition and "broker_account, broker_fill_id" in definition

    # Check strategy_knowledge_base integrity columns
    skb_cols = {c["name"] for c in inspector.get_columns("strategy_knowledge_base", schema="experiments")}
    assert {"kb_version", "is_trusted", "requested_theme", "executed_theme", "outcome_class"} <= skb_cols
