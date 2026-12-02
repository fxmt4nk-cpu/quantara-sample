"""Phase 8 M3: Institutional Macro & Crypto Financial Sentiment Engine.

Ingests real-time financial news headlines and scores market sentiment using
a financial domain lexicon (Loughran-McDonald, central bank policy terms,
and crypto market dynamics) with negation and intensifier parsing.

Produces a position size multiplier between 0.50x (sentiment headwind)
and 1.25x (sentiment alignment) for dynamic risk parity scaling.
"""

from __future__ import annotations

import html
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import aiohttp

logger = logging.getLogger(__name__)

# Standard headers for financial RSS endpoints
_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

# Curated financial keyword weights (positive = bullish, negative = bearish)
_BULLISH_KEYWORDS: dict[str, float] = {
    "rate cut": 2.0,
    "rate cuts": 2.0,
    "easing": 1.5,
    "dovish": 1.8,
    "soft landing": 1.5,
    "record high": 1.8,
    "all-time high": 2.0,
    "bull run": 1.8,
    "rally": 1.4,
    "rallies": 1.4,
    "surge": 1.4,
    "surges": 1.4,
    "breakout": 1.5,
    "inflows": 1.5,
    "inflow": 1.5,
    "accumulate": 1.2,
    "accumulation": 1.4,
    "beat": 1.2,
    "beats": 1.3,
    "outperform": 1.4,
    "outperformed": 1.4,
    "gain": 1.0,
    "gains": 1.1,
    "stimulus": 1.5,
    "optimism": 1.2,
    "recovery": 1.3,
    "rebound": 1.3,
    "rebounds": 1.3,
    "approval": 1.5,
    "approved": 1.5,
}

_BEARISH_KEYWORDS: dict[str, float] = {
    "rate hike": -2.0,
    "rate hikes": -2.0,
    "tightening": -1.5,
    "hawkish": -1.8,
    "recession": -1.8,
    "slump": -1.4,
    "slumps": -1.4,
    "crash": -2.0,
    "crashes": -2.0,
    "selloff": -1.8,
    "sell-off": -1.8,
    "bank run": -2.0,
    "default": -1.8,
    "liquidation": -1.6,
    "liquidations": -1.7,
    "outflows": -1.5,
    "outflow": -1.5,
    "miss": -1.2,
    "misses": -1.3,
    "steep loss": -1.6,
    "steep weekly loss": -1.8,
    "inflation spike": -1.8,
    "inflation surges": -1.8,
    "war": -1.5,
    "conflict": -1.2,
    "escalation": -1.5,
    "fraud": -2.0,
    "investigation": -1.3,
    "lawsuit": -1.3,
    "drop": -1.0,
    "drops": -1.0,
    "fall": -1.0,
    "falls": -1.0,
    "plummet": -1.8,
    "plummets": -1.8,
}

_NEGATION_WORDS: set[str] = {
    "not",
    "no",
    "never",
    "without",
    "fails to",
    "failed to",
    "barely",
    "hardly",
    "unlikely",
}


@dataclass(frozen=True)
class SentimentScore:
    """Consolidated sentiment score for an instrument or asset category."""

    symbol: str
    score: Decimal  # -1.00 (bearish) to +1.00 (bullish)
    label: str  # "BULLISH", "NEUTRAL", "BEARISH"
    confidence: Decimal  # 0.00 to 1.00
    headline_count: int
    headlines: list[str] = field(default_factory=list)
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def is_bullish(self) -> bool:
        return self.label == "BULLISH"

    @property
    def is_bearish(self) -> bool:
        return self.label == "BEARISH"


def score_headline(text: str) -> tuple[float, int]:
    """Score a single headline string using financial keywords with negation awareness.

    Returns:
        (total_score, match_count)
    """
    cleaned = html.unescape(text).lower()
    total_score = 0.0
    matches = 0

    # Search multi-word terms first, then single terms
    all_terms: list[tuple[str, float]] = sorted(
        list(_BULLISH_KEYWORDS.items()) + list(_BEARISH_KEYWORDS.items()),
        key=lambda x: -len(x[0]),
    )

    found_ranges: list[tuple[int, int]] = []

    for term, weight in all_terms:
        for m in re.finditer(r"\b" + re.escape(term) + r"\b", cleaned):
            start, end = m.start(), m.end()
            # Avoid overlapping match
            if any(s <= start and end <= e for s, e in found_ranges):
                continue
            found_ranges.append((start, end))

            # Look for negation within preceding 4 words
            prefix = cleaned[max(0, start - 30) : start].strip()
            negated = any(
                re.search(r"\b" + re.escape(neg) + r"\b", prefix) for neg in _NEGATION_WORDS
            )

            term_weight = -weight if negated else weight
            total_score += term_weight
            matches += 1

    return total_score, matches


class FinancialSentimentEngine:
    """Asynchronously ingests financial headlines and computes market sentiment scores."""

    # Feeds partitioned by asset class
    FEED_URLS: dict[str, list[str]] = {
        "CRYPTO": [
            "https://www.coindesk.com/arc/outboundfeeds/rss/",
            "https://news.google.com/rss/search?q=bitcoin+crypto+ethereum&hl=en-US&gl=US&ceid=US:en",
        ],
        "FOREX": [
            "https://news.google.com/rss/search?q=forex+dollar+euro+interest+rates&hl=en-US&gl=US&ceid=US:en",
        ],
        "METALS": [
            "https://news.google.com/rss/search?q=gold+price+bullion+fed&hl=en-US&gl=US&ceid=US:en",
        ],
    }

    SYMBOL_CLASS_MAP: dict[str, str] = {
        "BTCUSD": "CRYPTO",
        "BTCUSDT": "CRYPTO",
        "ETHUSD": "CRYPTO",
        "ETHUSDT": "CRYPTO",
        "SOLUSD": "CRYPTO",
        "SOLUSDT": "CRYPTO",
        "EURUSD": "FOREX",
        "GBPUSD": "FOREX",
        "USDJPY": "FOREX",
        "XAUUSD": "METALS",
    }

    def __init__(self, refresh_minutes: int = 20) -> None:
        self.refresh_minutes = refresh_minutes
        self._scores: dict[str, SentimentScore] = {}
        self._headlines_by_class: dict[str, list[str]] = {}
        self._running = False

    def get_sentiment(self, symbol: str) -> SentimentScore:
        """Return the current sentiment score for a symbol, or neutral default."""
        clean_sym = symbol.upper().replace("/", "")
        if clean_sym in self._scores:
            return self._scores[clean_sym]

        asset_class = self.SYMBOL_CLASS_MAP.get(clean_sym, "FOREX")
        if asset_class in self._scores:
            return self._scores[asset_class]

        return SentimentScore(
            symbol=symbol,
            score=Decimal("0.00"),
            label="NEUTRAL",
            confidence=Decimal("0.00"),
            headline_count=0,
            headlines=[],
        )

    def get_position_multiplier(self, symbol: str, side: str) -> Decimal:
        """Return sizing multiplier [0.50, 1.25] based on sentiment alignment.

        - Long trade + Bullish sentiment: 1.25x (confidence boost)
        - Long trade + Bearish sentiment: 0.50x (risk reduction)
        - Short trade + Bearish sentiment: 1.25x (confidence boost)
        - Short trade + Bullish sentiment: 0.50x (risk reduction)
        - Neutral: 1.00x
        """
        sentiment = self.get_sentiment(symbol)
        side_upper = side.upper()

        if side_upper == "LONG":
            if sentiment.score >= Decimal("0.25"):
                return Decimal("1.25")
            if sentiment.score <= Decimal("-0.25"):
                return Decimal("0.50")
        elif side_upper == "SHORT":
            if sentiment.score <= Decimal("-0.25"):
                return Decimal("1.25")
            if sentiment.score >= Decimal("0.25"):
                return Decimal("0.50")

        return Decimal("1.00")

    def parse_rss_xml(self, xml_text: str) -> list[str]:
        """Extract headline titles from standard RSS XML."""
        headlines: list[str] = []
        try:
            root = ET.fromstring(xml_text)
            for item in root.findall(".//item"):
                title = item.findtext("title")
                if title:
                    clean_title = re.sub(r"\s+", " ", title).strip()
                    if len(clean_title) > 10:
                        headlines.append(clean_title)
        except ET.ParseError as err:
            logger.debug("Failed to parse RSS XML: %s", err)
        return headlines

    def score_headlines(self, symbol: str, headlines: list[str]) -> SentimentScore:
        """Score a list of headlines and generate a normalized SentimentScore."""
        if not headlines:
            return SentimentScore(
                symbol=symbol,
                score=Decimal("0.00"),
                label="NEUTRAL",
                confidence=Decimal("0.00"),
                headline_count=0,
                headlines=[],
            )

        total_score = 0.0
        total_matches = 0

        for hl in headlines:
            s, m = score_headline(hl)
            total_score += s
            total_matches += m

        # Normalize score into [-1.0, 1.0]
        # Divide by max(1, total_matches) then soft clamp with tanh-like scaling
        if total_matches > 0:
            avg_score = total_score / (total_matches * 1.5)
            clamped = max(-1.0, min(1.0, avg_score))
        else:
            clamped = 0.0

        score_dec = Decimal(str(clamped)).quantize(Decimal("0.01"))
        conf = min(1.0, total_matches / 10.0)
        conf_dec = Decimal(str(conf)).quantize(Decimal("0.01"))

        if score_dec >= Decimal("0.20"):
            label = "BULLISH"
        elif score_dec <= Decimal("-0.20"):
            label = "BEARISH"
        else:
            label = "NEUTRAL"

        return SentimentScore(
            symbol=symbol,
            score=score_dec,
            label=label,
            confidence=conf_dec,
            headline_count=len(headlines),
            headlines=headlines[:5],
        )

    async def fetch_category_headlines(
        self,
        session: aiohttp.ClientSession,
        urls: list[str],
    ) -> list[str]:
        """Fetch and aggregate headlines from multiple RSS URLs."""
        import aiohttp as _aio

        aggregated: list[str] = []
        headers = {"User-Agent": _USER_AGENT}

        for url in urls:
            try:
                async with session.get(
                    url, headers=headers, timeout=_aio.ClientTimeout(total=8)
                ) as resp:
                    if resp.status == 200:
                        raw = await resp.text()
                        parsed = self.parse_rss_xml(raw)
                        aggregated.extend(parsed)
                    else:
                        logger.debug("RSS feed HTTP %d for %s", resp.status, url)
            except Exception as err:
                logger.debug("RSS fetch failed for %s: %s", url, err)

        return aggregated

    async def refresh_once(self, session: aiohttp.ClientSession) -> dict[str, SentimentScore]:
        """Fetch headlines across all asset classes and update sentiment scores."""
        for asset_class, urls in self.FEED_URLS.items():
            headlines = await self.fetch_category_headlines(session, urls)
            if headlines:
                self._headlines_by_class[asset_class] = headlines
                class_score = self.score_headlines(asset_class, headlines)
                self._scores[asset_class] = class_score
                logger.info(
                    "Sentiment [%s]: %s (score=%.2f, conf=%.2f, items=%d)",
                    asset_class,
                    class_score.label,
                    float(class_score.score),
                    float(class_score.confidence),
                    class_score.headline_count,
                )

                # Map asset class score to individual member symbols
                for sym, ac in self.SYMBOL_CLASS_MAP.items():
                    if ac == asset_class:
                        self._scores[sym] = SentimentScore(
                            symbol=sym,
                            score=class_score.score,
                            label=class_score.label,
                            confidence=class_score.confidence,
                            headline_count=class_score.headline_count,
                            headlines=class_score.headlines,
                            updated_at=class_score.updated_at,
                        )

        return dict(self._scores)

    async def run(self) -> None:
        """Background daemon task: refresh sentiment every `refresh_minutes`."""
        import asyncio

        import aiohttp

        self._running = True
        logger.info(
            "FinancialSentimentEngine started (refresh every %d min).", self.refresh_minutes
        )

        async with aiohttp.ClientSession() as session:
            while self._running:
                try:
                    await self.refresh_once(session)
                except Exception as err:
                    logger.error("Error in FinancialSentimentEngine cycle: %s", err)

                try:
                    await asyncio.sleep(self.refresh_minutes * 60)
                except asyncio.CancelledError:
                    break

    def stop(self) -> None:
        self._running = False
