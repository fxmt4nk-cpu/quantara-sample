"""Phase 8 M3: Comprehensive tests for FinancialSentimentEngine and /sentiment."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from uuid import uuid4

from quantara.control.audit import AtlasAuditLogger
from quantara.control.auth import AtlasRBACManager, AtlasRole, AtlasUser
from quantara.control.router import AtlasRouter
from quantara.control.store import AtlasOperationsStore
from quantara.control.views import AtlasViewFormatter
from quantara.trading.sentiment import (
    FinancialSentimentEngine,
    SentimentScore,
    score_headline,
)

_SAMPLE_RSS = """\
<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>Crypto News</title>
  <item>
    <title>Bitcoin rallies to record high amid massive ETF inflows</title>
  </item>
  <item>
    <title>Federal Reserve announces surprise rate cut to stimulate growth</title>
  </item>
  <item>
    <title>Crypto exchange suffers severe liquidation and default risks</title>
  </item>
</channel>
</rss>
"""


# ---------------------------------------------------------------------------
# Headline Scoring & Negation
# ---------------------------------------------------------------------------


def test_score_headline_bullish() -> None:
    text = "Bitcoin rallies to record high with surging institutional inflows"
    score, count = score_headline(text)
    assert score > 0.0
    assert count >= 2


def test_score_headline_bearish() -> None:
    text = "Major bank crash leads to steep weekly loss and liquidation fears"
    score, count = score_headline(text)
    assert score < 0.0
    assert count >= 2


def test_score_headline_negation() -> None:
    # "no rate cut" should flip bullish "rate cut" (+2.0) into bearish (-2.0)
    score_pos, _ = score_headline("Fed signals rate cut")
    score_neg, _ = score_headline("Fed signals no rate cut")
    assert score_pos > 0.0
    assert score_neg < 0.0


# ---------------------------------------------------------------------------
# Sizing Multiplier Logic
# ---------------------------------------------------------------------------


def test_position_multiplier_long_bullish() -> None:
    engine = FinancialSentimentEngine()
    engine._scores["BTCUSDT"] = SentimentScore(
        symbol="BTCUSDT",
        score=Decimal("0.45"),
        label="BULLISH",
        confidence=Decimal("0.80"),
        headline_count=10,
    )
    # Long trade with bullish tailwind gets 1.25x
    assert engine.get_position_multiplier("BTCUSDT", "LONG") == Decimal("1.25")
    # Short trade against bullish sentiment gets cut to 0.50x
    assert engine.get_position_multiplier("BTCUSDT", "SHORT") == Decimal("0.50")


def test_position_multiplier_short_bearish() -> None:
    engine = FinancialSentimentEngine()
    engine._scores["EURUSD"] = SentimentScore(
        symbol="EURUSD",
        score=Decimal("-0.50"),
        label="BEARISH",
        confidence=Decimal("0.75"),
        headline_count=8,
    )
    # Short trade with bearish alignment gets 1.25x
    assert engine.get_position_multiplier("EURUSD", "SHORT") == Decimal("1.25")
    # Long trade against bearish sentiment gets cut to 0.50x
    assert engine.get_position_multiplier("EURUSD", "LONG") == Decimal("0.50")


def test_position_multiplier_neutral() -> None:
    engine = FinancialSentimentEngine()
    engine._scores["SOLUSDT"] = SentimentScore(
        symbol="SOLUSDT",
        score=Decimal("0.05"),
        label="NEUTRAL",
        confidence=Decimal("0.20"),
        headline_count=2,
    )
    assert engine.get_position_multiplier("SOLUSDT", "LONG") == Decimal("1.00")
    assert engine.get_position_multiplier("SOLUSDT", "SHORT") == Decimal("1.00")


# ---------------------------------------------------------------------------
# RSS Parsing & Headline Scoring
# ---------------------------------------------------------------------------


def test_parse_rss_xml() -> None:
    engine = FinancialSentimentEngine()
    headlines = engine.parse_rss_xml(_SAMPLE_RSS)
    assert len(headlines) == 3
    assert "Bitcoin rallies" in headlines[0]


def test_score_headlines_aggregation() -> None:
    engine = FinancialSentimentEngine()
    headlines = [
        "Gold rallies to all-time high as rate cuts loom",
        "Bullish momentum accelerates across precious metals",
    ]
    score = engine.score_headlines("METALS", headlines)
    assert score.is_bullish
    assert score.score > Decimal("0.20")
    assert score.headline_count == 2


# ---------------------------------------------------------------------------
# Views & Telegram Router Integration
# ---------------------------------------------------------------------------


def test_sentiment_view() -> None:
    scores = {
        "CRYPTO": SentimentScore(
            symbol="CRYPTO",
            score=Decimal("0.40"),
            label="BULLISH",
            confidence=Decimal("0.70"),
            headline_count=15,
            headlines=["Bitcoin reaches $85k", "Institutional inflows surge"],
        ),
        "FOREX": SentimentScore(
            symbol="FOREX",
            score=Decimal("-0.35"),
            label="BEARISH",
            confidence=Decimal("0.60"),
            headline_count=12,
            headlines=["Dollar slumps after soft data"],
        ),
    }
    text, markup = AtlasViewFormatter.sentiment_view(scores)
    assert "MACRO & CRYPTO SENTIMENT" in text
    assert "CRYPTO" in text
    assert "BULLISH" in text
    assert "inline_keyboard" in markup


def test_sentiment_command_in_router() -> None:
    rbac = AtlasRBACManager()
    tg_id = "112233"
    rbac.register_user(
        AtlasUser(
            user_id=uuid4(),
            telegram_id=tg_id,
            username="jay",
            display_name="Jay",
            role=AtlasRole.SUPER_ADMIN,
        )
    )
    router = AtlasRouter(
        rbac=rbac,
        audit_logger=AtlasAuditLogger(),
        store=AtlasOperationsStore(),
        environment="PAPER",
    )
    engine = FinancialSentimentEngine()
    engine._scores["CRYPTO"] = SentimentScore(
        symbol="CRYPTO",
        score=Decimal("0.50"),
        label="BULLISH",
        confidence=Decimal("0.90"),
        headline_count=20,
    )
    router._sentiment_engine = engine

    resp = asyncio.run(router.handle_message(tg_id, "/sentiment"))
    assert "MACRO & CRYPTO SENTIMENT" in resp.text
    assert "CRYPTO" in resp.text
