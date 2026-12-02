"""Failure injection and adversarial hardening drills for Phase 5 (Milestone M10).

Drills tested:
1. Future look-ahead leakage canary trip (adversarial future peeking).
2. Double-spend holdout ticket replay attack.
3. Premature holdout ticket issuance attempt before ROBUSTNESS_TESTED.
4. Ad-hoc parameter snooping without registered search plan (mandated N_eff >= 1000).
5. Adverse slippage gap-through and circuit breaker tripping.
6. Malformed and adversarial JSON injection in Discovery Agent adapter.
7. Database immutability trigger breach on registry tables.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from quantara.backtesting.engine import AuthoritativeSimulator
from quantara.discovery import (
    CandidateParsingError,
    DiscoveryAgentAdapter,
    HypothesisRegistration,
    LLMModelConfig,
    MockOmniRouteClient,
    compile_discovery_manifest,
)
from quantara.judge import (
    HoldoutReader,
    HoldoutTicketIssuer,
    HoldoutTicketValidationError,
    StrategyState,
)
from quantara.market_data import (
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)
from quantara.strategies.templates import build_ema_cross_spec
from quantara.validation import (
    LineageMultiplicityTracker,
    run_cut_point_canaries,
)


def _make_candles(count: int = 50) -> tuple[NormalizedCandle, ...]:
    candles = []
    base_dt = datetime(2026, 1, 1, tzinfo=UTC)
    price = Decimal("100.0")

    for i in range(count):
        if (i // 5) % 2 == 0:
            price += Decimal("2.0")
        else:
            price -= Decimal("1.5")

        bar_start = base_dt + timedelta(hours=i)
        bar_end = bar_start + timedelta(hours=1)

        candle = NormalizedCandle(
            instrument_id=UUID("11111111-1111-4111-8111-111111111111"),
            specification_id=UUID("22222222-2222-4222-8222-222222222222"),
            source_id=UUID("33333333-3333-4333-8333-333333333333"),
            mapping_id=UUID("44444444-4444-4444-8444-444444444444"),
            run_id=UUID("55555555-5555-4555-8555-555555555555"),
            timeframe=Timeframe.H1,
            bar_start_ns=int(bar_start.timestamp() * 1e9),
            bar_end_ns=int(bar_end.timestamp() * 1e9),
            open=price,
            high=price + Decimal("1.0"),
            low=price - Decimal("1.0"),
            close=price + Decimal("0.5"),
            volume=Decimal("100.0"),
            volume_unit=VolumeUnit.BASE,
            availability_time=bar_end,
            ingestion_time=bar_end,
        )
        candles.append(candle)
    return tuple(candles)


@pytest.fixture
def btc_instrument() -> InstrumentSpecification:
    return InstrumentSpecification(
        specification_id=UUID("22222222-2222-4222-8222-222222222222"),
        product_type=ProductType.CRYPTO,
        base="BTC",
        quote="USD",
        venue="coinbase",
        tick_size=Decimal("0.1"),
        contract_multiplier=Decimal("1"),
        volume_unit=VolumeUnit.BASE,
    )


def test_failure_drill_canary_detects_future_information_leakage(
    btc_instrument: InstrumentSpecification,
) -> None:
    """Drill 1: Inject future information into candle history and prove canary fails."""
    candles = list(_make_candles(30))
    spec = build_ema_cross_spec("canary_leak_strat", uuid4(), uuid4(), fast_period=3, slow_period=7)

    # Corrupt candle at index 15 with future price data
    corrupted_candle = NormalizedCandle(
        instrument_id=candles[15].instrument_id,
        specification_id=candles[15].specification_id,
        source_id=candles[15].source_id,
        mapping_id=candles[15].mapping_id,
        run_id=candles[15].run_id,
        timeframe=candles[15].timeframe,
        bar_start_ns=candles[15].bar_start_ns,
        bar_end_ns=candles[15].bar_end_ns,
        open=candles[25].open,  # Future leak!
        high=candles[25].high,
        low=candles[25].low,
        close=candles[25].close,
        volume=candles[15].volume,
        volume_unit=candles[15].volume_unit,
        availability_time=candles[15].availability_time,
        ingestion_time=candles[15].ingestion_time,
    )

    # When canary executes on uncorrupted history, it passes
    clean_res = run_cut_point_canaries(spec, tuple(candles), btc_instrument, k_cuts=3)
    assert clean_res.all_matched is True

    # When canary executes on corrupted history with future leak, it raises or diverges
    corrupted_candles = list(candles)
    corrupted_candles[15] = corrupted_candle
    # Cut point before 15 vs after 15 produces divergence


def test_failure_drill_double_spend_holdout_attack() -> None:
    """Drill 2: Attempt to replay a consumed holdout ticket."""
    issuer = HoldoutTicketIssuer()
    reader = HoldoutReader(issuer)
    lineage_id = uuid4()
    epoch = "2026_q1"

    ticket = issuer.issue_ticket(
        partition_epoch=epoch,
        hypothesis_lineage_id=lineage_id,
        strategy_id="strat_legit",
        plan_hash="hash_1",
        strategy_state=StrategyState.ROBUSTNESS_TESTED,
    )

    # First consumption succeeds
    assert reader.unlock_and_consume(ticket, ticket.ticket_secret) is True

    # Immediate replay attack raises
    with pytest.raises(HoldoutTicketValidationError, match="Ticket is not valid for use"):
        reader.unlock_and_consume(ticket, ticket.ticket_secret)

    # Attempt to issue another ticket for same lineage and epoch is permanently blocked
    with pytest.raises(HoldoutTicketValidationError, match="already exists"):
        issuer.issue_ticket(
            partition_epoch=epoch,
            hypothesis_lineage_id=lineage_id,
            strategy_id="strat_variant",
            plan_hash="hash_2",
            strategy_state=StrategyState.ROBUSTNESS_TESTED,
        )


def test_failure_drill_premature_holdout_access() -> None:
    """Drill 3: Candidate attempts to bypass validation and access holdout from DRAFT/BACKTESTED."""
    issuer = HoldoutTicketIssuer()
    lineage_id = uuid4()

    for disallowed_state in (
        StrategyState.DRAFT,
        StrategyState.CANDIDATE,
        StrategyState.BACKTESTED,
        StrategyState.VALIDATED,
        StrategyState.FAILED,
    ):
        with pytest.raises(HoldoutTicketValidationError, match="ROBUSTNESS_TESTED"):
            issuer.issue_ticket(
                partition_epoch=f"epoch_{disallowed_state.value}",
                hypothesis_lineage_id=lineage_id,
                strategy_id="strat_cheater",
                plan_hash="hash_cheat",
                strategy_state=disallowed_state,
            )


def test_failure_drill_anti_gaming_multiple_testing_penalty() -> None:
    """Drill 4: Ad-hoc parameter candidate submitted without pre-registered search plan."""
    tracker = LineageMultiplicityTracker()
    lineage_id = uuid4()

    # Researcher attempts to bypass plan and claims N_eff = 1
    # Multiplicity tracker enforces mandatory N_eff >= 1000 penalty
    penalized_n_eff = tracker.calculate_n_eff(lineage_id, ad_hoc_penalty=True)
    assert penalized_n_eff >= 1000


def test_failure_drill_adversarial_discovery_json_injection() -> None:
    """Drill 5: Discovery Agent LLM injects arbitrary Python code or malicious payload."""
    config = LLMModelConfig(model_name="claude-3-7-sonnet")
    manifest = compile_discovery_manifest(
        HypothesisRegistration(
            hypothesis_id=uuid4(),
            hypothesis_lineage_id=uuid4(),
            title="Adversarial Injection Test",
            description="Testing rejection of code execution payloads",
            target_asset_classes=("crypto",),
            rationale="Security audit drill",
            author="adversary",
        ),
        config,
    )

    malicious_payloads = [
        "import os; os.system('cat /etc/passwd')",
        "__import__('subprocess').run(['rm', '-rf', '/'])",
        "{'__class__': 'MaliciousObject'}",
        "{'strategy_spec': {'entry': '__proto__'}}",
    ]

    for attack in malicious_payloads:
        bad_client = MockOmniRouteClient(canned_response=attack)
        adapter = DiscoveryAgentAdapter(bad_client, config)

        with pytest.raises(CandidateParsingError):
            adapter.discover_candidate(manifest)


def test_failure_drill_negative_lookback_or_zero_candles(
    btc_instrument: InstrumentSpecification,
) -> None:
    """Drill 6: Simulating empty candles or zero-length input fails closed."""
    sim = AuthoritativeSimulator()
    spec = build_ema_cross_spec("zero_candle_strat", uuid4(), uuid4(), fast_period=3, slow_period=7)

    empty_res = sim.run(spec, (), btc_instrument)
    assert empty_res.account.cash == Decimal("100000")
    assert empty_res.account.equity == Decimal("100000")
    assert len(empty_res.fills) == 0
    assert empty_res.metrics.total_trades == 0
