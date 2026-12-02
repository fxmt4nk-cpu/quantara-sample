"""Unit tests for Phase 6 - Multi-armed bandit allocation, near-miss mutation, and candidate deduplication."""

from __future__ import annotations

from pathlib import Path

import pytest

from quantara.factory.bandit import (
    CandidateDeduplicator,
    CellBanditAllocator,
    NearMissMutator,
    ResearchCell,
)
from quantara.validation.ledger import LineageMultiplicityTracker


def test_research_cell_enforces_absolute_sol_ban() -> None:
    # Allowed symbols pass
    cell = ResearchCell(symbol="EUR/USD", timeframe="15m", theme="LONDON_SWEEP")
    assert cell.symbol == "EUR/USD"

    # SOL variations are strictly banned
    for banned in ("SOL", "SOL/USD", "SOLUSDT", "sol_usd"):
        with pytest.raises(ValueError, match="banned"):
            ResearchCell(symbol=banned, timeframe="15m", theme="LONDON_SWEEP")


def test_bandit_reward_computation_scaling() -> None:
    # 0 gates passed, 0 trades -> 0.0
    r0 = CellBanditAllocator.compute_reward(gates_passed=0, total_gates=5, wfo_efficiency=0.0, total_trades=0)
    assert r0 == 0.0

    # 4 gates passed, 0.8 efficiency, 30 trades, promoted -> tiered WFO/promotion reward = 1.0
    r_high = CellBanditAllocator.compute_reward(
        gates_passed=4, total_gates=5, wfo_efficiency=0.8, total_trades=30, is_promoted=True
    )
    assert r_high == 1.0


def test_bandit_shifts_allocation_toward_high_reward_cell(tmp_path: Path) -> None:
    cells = [
        ResearchCell("EUR/USD", "15m", "LONDON_SWEEP"),
        ResearchCell("GBP/USD", "15m", "SESSION_EXHAUSTION"),
        ResearchCell("USD/JPY", "15m", "TREND_PULLBACK"),
        ResearchCell("XAU/USD", "15m", "VOLATILITY_EXPANSION"),
        ResearchCell("BTC/USD", "1h", "MTF_MOMENTUM"),
    ]

    bandit = CellBanditAllocator(
        cells=cells,
        exploration_floor=0.20,
        max_cell_share=0.50,
        persistence_path=tmp_path / "bandit.json",
        seed=42,
    )

    high_reward_cell = cells[0]  # EUR/USD London Sweep

    # Simulate 100 trials: cell 0 yields 1.0 reward, others yield 0.05
    for _ in range(100):
        chosen = bandit.select_cell()
        if chosen.cell_key == high_reward_cell.cell_key:
            bandit.record_outcome(chosen, 1.0)
        else:
            bandit.record_outcome(chosen, 0.05)

    dist = bandit.get_allocation_distribution()
    # High-reward cell should receive significantly more pulls than low-reward cells
    assert dist[high_reward_cell.cell_key] > dist[cells[1].cell_key]
    assert dist[high_reward_cell.cell_key] > 0.30

    # Test state persistence & reloading
    bandit_reloaded = CellBanditAllocator(
        cells=cells,
        persistence_path=tmp_path / "bandit.json",
    )
    assert bandit_reloaded.total_pulls == 100
    assert bandit_reloaded.stats[high_reward_cell.cell_key].pulls == bandit.stats[high_reward_cell.cell_key].pulls


def test_near_miss_mutator_perturbs_within_bounds_and_records_multiplicity(tmp_path: Path) -> None:
    ledger_path = tmp_path / "ledger.json"
    tracker = LineageMultiplicityTracker(ledger_path=ledger_path)

    mutator = NearMissMutator(tracker=tracker, seed=123)
    orig_params = {
        "lookback_period": 20,
        "entry_threshold": 1.5,
        "stop_loss_atr": 2.0,
    }
    bounds = {
        "lookback_period": (10.0, 50.0),
        "entry_threshold": (0.5, 3.0),
        "stop_loss_atr": (1.0, 4.0),
    }

    initial_trials = tracker.get_epoch_trials("2026-11-HOLD")
    mutated = mutator.mutate_parameters(
        parameters=orig_params,
        parameter_bounds=bounds,
        mutation_rate=0.15,
        partition_epoch="2026-11-HOLD",
    )

    # Values must remain within bounds
    assert 10 <= mutated["lookback_period"] <= 50
    assert 0.5 <= mutated["entry_threshold"] <= 3.0
    assert 1.0 <= mutated["stop_loss_atr"] <= 4.0

    # Multiplicity tracker count must increment
    after_trials = tracker.get_epoch_trials("2026-11-HOLD")
    assert after_trials == initial_trials + 1


def test_candidate_deduplicator_and_archetype_cap() -> None:
    dedup = CandidateDeduplicator(max_archetype_share=0.30)

    # 1. Deduplication
    assert not dedup.is_duplicate("struct_hash_1", "param_hash_1")
    dedup.register_candidate("struct_hash_1", "param_hash_1", archetype="SWEEP")
    assert dedup.is_duplicate("struct_hash_1", "param_hash_1")
    assert not dedup.is_duplicate("struct_hash_1", "param_hash_2")

    # 2. Archetype concentration caps (ADR-33: max 30% per archetype once >= 5 candidates)
    # Register 4 more candidates of other archetypes
    dedup.register_candidate("struct_2", "param_2", archetype="TREND")
    dedup.register_candidate("struct_3", "param_3", archetype="EXHAUSTION")
    dedup.register_candidate("struct_4", "param_4", archetype="BREAKOUT")
    dedup.register_candidate("struct_5", "param_5", archetype="MOMENTUM")

    # Total = 5 candidates. SWEEP has 1/5 = 20%
    assert dedup.can_enroll_archetype("SWEEP") is True

    # Register another SWEEP -> 2/6 = 33.3% > 30%
    dedup.register_candidate("struct_6", "param_6", archetype="SWEEP")
    assert dedup.can_enroll_archetype("SWEEP") is False  # Capped at 30%
    assert dedup.can_enroll_archetype("TREND") is True


def test_candidate_deduplicator_pair_isolation() -> None:
    dedup = CandidateDeduplicator(max_archetype_share=0.30)
    dedup.register_candidate("struct_hash_1", "param_hash_1", archetype="SWEEP")
    dedup.register_candidate("struct_hash_2", "param_hash_2", archetype="TREND")
    assert dedup.is_duplicate("struct_hash_1", "param_hash_1")
    assert not dedup.is_duplicate("struct_hash_1", "param_hash_2")
    assert not dedup.is_duplicate("struct_hash_2", "param_hash_1")
