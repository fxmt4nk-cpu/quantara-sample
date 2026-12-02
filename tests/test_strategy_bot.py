"""Tests for Alpha Factory StrategyBot (@quantara2_bot) Handler & Commands."""

import json
from collections.abc import Generator
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from quantara.factory.strategy_bot import StrategyBotHandler

FOUNDER_ID = "100000000"
ATTACKER_ID = "999999999"


@pytest.fixture
def temp_specs_dir() -> Generator[Path, None, None]:
    with TemporaryDirectory() as tmpdir:
        specs_dir = Path(tmpdir)
        # Create a sample strategy spec
        sample_spec = {
            "strategy_key": "scraped_diamond_xauusd",
            "schema_version": "strategy-spec/1",
            "universe": {"instruments": ["XAU/USD"], "timeframes": ["H1"]},
            "entry": {"condition": {"op": "cross_below", "a": "rsi_val", "b": "30"}},
            "exit": {
                "signal": {"op": "cross_above", "a": "rsi_val", "b": "70"},
                "stop": {"type": "atr_multiple", "k": "1.5"},
                "time_stop_bars": 48,
            },
            "parameters": {"rsi_period": "9", "oversold": "30", "overbought": "70"},
        }
        (specs_dir / "scraped_diamond_xauusd.json").write_text(json.dumps(sample_spec))
        yield specs_dir


@pytest.mark.anyio
async def test_strategy_bot_help(temp_specs_dir: Path) -> None:
    handler = StrategyBotHandler(specs_dir=temp_specs_dir, founder_tg_id=FOUNDER_ID)
    text, markup = await handler.handle_message(FOUNDER_ID, "/help")
    assert "QUANTARA ALPHA FACTORY CONSOLE" in text
    assert "/enroll" in text
    assert "/review" in text
    assert "/candidates" in text


@pytest.mark.anyio
async def test_strategy_bot_unauthorized_access(temp_specs_dir: Path) -> None:
    handler = StrategyBotHandler(specs_dir=temp_specs_dir, founder_tg_id=FOUNDER_ID)
    text, markup = await handler.handle_message(ATTACKER_ID, "/enroll scraped_diamond_xauusd")
    assert "ACCESS DENIED" in text

    text, markup = await handler.handle_message(ATTACKER_ID, "/reject scraped_diamond_xauusd")
    assert "ACCESS DENIED" in text

    text, markup = await handler.handle_message(ATTACKER_ID, "/crawl XAUUSD")
    assert "ACCESS DENIED" in text


@pytest.mark.anyio
async def test_strategy_bot_specs_listing(temp_specs_dir: Path) -> None:
    handler = StrategyBotHandler(specs_dir=temp_specs_dir, founder_tg_id=FOUNDER_ID)
    text, markup = await handler.handle_message(FOUNDER_ID, "/specs")
    assert "scraped_diamond_xauusd" in text
    assert "UNREVIEWED" in text


@pytest.mark.anyio
async def test_strategy_bot_review(temp_specs_dir: Path) -> None:
    handler = StrategyBotHandler(specs_dir=temp_specs_dir, founder_tg_id=FOUNDER_ID)
    text, markup = await handler.handle_message(FOUNDER_ID, "/review scraped_diamond_xauusd")
    assert "ALPHA FACTORY STRATEGY REVIEW" in text
    assert "scraped_diamond_xauusd" in text
    assert "XAU/USD" in text
    assert "RSI Mean Reversion" in text
    assert markup is not None
    assert "inline_keyboard" in markup


@pytest.mark.anyio
async def test_strategy_bot_candidates(temp_specs_dir: Path) -> None:
    handler = StrategyBotHandler(specs_dir=temp_specs_dir, founder_tg_id=FOUNDER_ID)
    text, markup = await handler.handle_message(FOUNDER_ID, "/candidates")
    assert "scraped_diamond_xauusd" in text
    assert "XAU/USD" in text
    assert markup is not None


@pytest.mark.anyio
async def test_strategy_bot_enroll_and_receipt(temp_specs_dir: Path) -> None:
    handler = StrategyBotHandler(specs_dir=temp_specs_dir, founder_tg_id=FOUNDER_ID)

    # Enroll
    receipt, markup = await handler.handle_message(
        FOUNDER_ID, "/enroll scraped_diamond_xauusd ACC-PAPER"
    )
    assert "ENROLLMENT RECEIPT — STRATEGY ACTIVATED" in receipt
    assert "STRATEGY ENROLLED TO PAPER TRADING" in receipt
    assert "scraped_diamond_xauusd" in receipt
    assert "ACC-PAPER" in receipt
    assert "ARMED &amp; ACTIVE" in receipt or "ARMED & ACTIVE" in receipt

    # Verify persisted in enrolled_strategies.json
    enrolled = handler.get_enrolled_strategies()
    assert "scraped_diamond_xauusd" in enrolled
    assert enrolled["scraped_diamond_xauusd"]["status"] == "ACTIVE"

    # Candidates should now be empty
    cand_text, _ = await handler.handle_message(FOUNDER_ID, "/candidates")
    assert "Candidate Queue Empty" in cand_text


@pytest.mark.anyio
async def test_strategy_bot_reject_flow(temp_specs_dir: Path) -> None:
    handler = StrategyBotHandler(specs_dir=temp_specs_dir, founder_tg_id=FOUNDER_ID)

    # Reject
    text, _ = await handler.handle_message(
        FOUNDER_ID, "/reject scraped_diamond_xauusd High correlation with existing alpha"
    )
    assert "STRATEGY CANDIDATE REJECTED" in text
    assert "scraped_diamond_xauusd" in text
    assert "High correlation with existing alpha" in text

    # Attempting to enroll a rejected strategy fails
    enroll_fail, _ = await handler.handle_message(FOUNDER_ID, "/enroll scraped_diamond_xauusd")
    assert "Cannot enroll" in enroll_fail
    assert "previously rejected" in enroll_fail or "was rejected" in enroll_fail


@pytest.mark.anyio
async def test_strategy_bot_callback_query(temp_specs_dir: Path) -> None:
    handler = StrategyBotHandler(specs_dir=temp_specs_dir, founder_tg_id=FOUNDER_ID)

    # Button tap callback
    text, markup, alert = await handler.handle_callback(
        sender_id=FOUNDER_ID,
        callback_data="enroll:scraped_diamond_xauusd",
        callback_id="cb_test_01",
    )
    assert "ENROLLMENT RECEIPT" in text
    assert "scraped_diamond_xauusd" in text
    assert alert == "Enrolled scraped_diamond_xauusd"


@pytest.mark.anyio
async def test_strategy_bot_factory_telemetry(temp_specs_dir: Path) -> None:
    handler = StrategyBotHandler(specs_dir=temp_specs_dir, founder_tg_id=FOUNDER_ID)
    text, _ = await handler.handle_message(FOUNDER_ID, "/factory")
    assert "QUANTARA ALPHA FACTORY TELEMETRY" in text
    assert "Node ID" in text
    assert "Air-Gap" in text


@pytest.mark.anyio
async def test_strategy_bot_soak_and_performance_commands(temp_specs_dir: Path) -> None:
    handler = StrategyBotHandler(specs_dir=temp_specs_dir, founder_tg_id=FOUNDER_ID)

    # 1. Enroll strategy
    await handler.handle_message(FOUNDER_ID, "/enroll scraped_diamond_xauusd ACC-PAPER")

    # 2. Check /soak scorecard
    soak_text, markup = await handler.handle_message(FOUNDER_ID, "/soak")
    assert "PAPER SOAK SCORECARD" in soak_text
    assert "scraped_diamond_xauusd" in soak_text
    assert "ADR-27" in soak_text
    assert markup is not None

    # 3. Check /performance detailed audit
    perf_text, perf_markup = await handler.handle_message(
        FOUNDER_ID, "/performance scraped_diamond_xauusd"
    )
    assert "STRATEGY PERFORMANCE AUDIT" in perf_text
    assert "scraped_diamond_xauusd" in perf_text
    assert "Stage 6 PAPER_SOAK_APPROVED Gate Status" in perf_text
    assert "Soak Duration" in perf_text


@pytest.mark.anyio
async def test_strategy_bot_performance_command_enhancements(temp_specs_dir: Path) -> None:
    handler = StrategyBotHandler(specs_dir=temp_specs_dir, founder_tg_id=FOUNDER_ID)

    # 1. /performance with no args returns enrolled buttons
    await handler.handle_message(FOUNDER_ID, "/enroll scraped_diamond_xauusd ACC-PAPER")
    no_args_text, no_args_markup = await handler.handle_message(FOUNDER_ID, "/performance")
    assert "Usage" in no_args_text
    assert no_args_markup is not None
    assert "inline_keyboard" in no_args_markup

    # 2. /performance with bot mention (/performance@Quantara2_bot)
    mention_text, _ = await handler.handle_message(
        FOUNDER_ID, "/performance@Quantara2_bot scraped_diamond_xauusd"
    )
    assert "STRATEGY PERFORMANCE AUDIT" in mention_text
    assert "scraped_diamond_xauusd" in mention_text

    # 3. /performance on an un-enrolled spec candidate returns helpful candidate card
    sample_candidate = {
        "strategy_key": "candidate_london_breakout",
        "schema_version": "strategy-spec/1",
        "universe": {"instruments": ["EUR/USD"], "timeframes": ["M15"]},
        "entry": {"condition": {"op": "gt", "a": "close", "b": "open"}},
        "exit": {"signal": {"op": "lt", "a": "close", "b": "open"}},
    }
    (temp_specs_dir / "candidate_london_breakout.json").write_text(json.dumps(sample_candidate))
    cand_text, cand_markup = await handler.handle_message(
        FOUNDER_ID, "/performance candidate_london_breakout"
    )
    assert "Strategy Candidate Found" in cand_text
    assert "candidate_london_breakout" in cand_text
    assert "/review" in cand_text
    assert "/enroll" in cand_text
    assert cand_markup is not None

    # 4. /performance <strategy> (with literal angle brackets) safely escapes HTML
    bracket_text, _ = await handler.handle_message(FOUNDER_ID, "/performance <strategy>")
    assert "&lt;strategy&gt;" in bracket_text
    assert "<strategy>" not in bracket_text  # Must not contain unescaped HTML tag

    # 5. /performance <key> (with angle brackets around valid key) resolves cleanly
    bracket_strat_text, _ = await handler.handle_message(
        FOUNDER_ID, "/performance <scraped_diamond_xauusd>"
    )
    assert "STRATEGY PERFORMANCE AUDIT" in bracket_strat_text
    assert "scraped_diamond_xauusd" in bracket_strat_text

    # 6. /performance diamond (shorthand keyword) resolves cleanly
    shorthand_text, _ = await handler.handle_message(FOUNDER_ID, "/performance diamond")
    assert "STRATEGY PERFORMANCE AUDIT" in shorthand_text
    assert "scraped_diamond_xauusd" in shorthand_text
