"""Quantara Macro News Alpha Engine & PEAD Sensitivity Analyzer (ADR-12, ADR-14).

Computes point-in-time consensus surprises, maps asset sensitivity vectors,
and enforces the ECN spread-normalization gate for institutional news drift exploitation.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from dotenv import load_dotenv
from sqlalchemy import text

load_dotenv(".env", override=False)
from quantara.database import create_database_engine  # noqa: E402

logger = logging.getLogger("quantara.factory.macro_engine")

# Baseline historical standard deviations for macro errors (sigma_error)
# Standard deviation of (Actual - Forecast) over 24-month rolling window
DEFAULT_SIGMA_ERROR: dict[str, float] = {
    "US_NFP": 55.0,  # 55k jobs standard deviation
    "US_CPI_YOY": 0.15,  # 0.15% inflation deviation
    "US_CORE_CPI_MOM": 0.08,  # 0.08% MoM deviation
    "US_FED_RATE": 0.10,  # 10 bps surprise
    "US_RETAIL_SALES": 0.40,  # 0.40% deviation
    "EU_CPI_YOY": 0.20,  # 0.20% eurozone inflation deviation
    "EU_ECB_RATE": 0.10,  # 10 bps ECB rate surprise
    "UK_CPI_YOY": 0.25,  # 0.25% UK inflation deviation
    "UK_BOE_RATE": 0.15,  # 15 bps BOE rate surprise
    "JP_BOJ_RATE": 0.10,  # 10 bps BOJ surprise
}

# Baseline spreads in pips / cents (24h EMA reference)
BASELINE_SPREADS: dict[str, float] = {
    "EUR/USD": 0.8,  # 0.8 pips
    "GBP/USD": 1.2,  # 1.2 pips
    "USD/JPY": 0.9,  # 0.9 pips
    "XAU/USD": 18.0,  # 18 cents
}


@dataclass
class MacroSurpriseEvent:
    event_id: str
    event_key: str
    country_code: str
    title: str
    importance: str
    event_time: datetime
    actual: float | None
    forecast: float | None
    previous: float | None
    surprise_z_score: float | None
    direction_bias: str  # BULLISH, BEARISH, NEUTRAL
    affected_instruments: dict[str, str]  # e.g. {'EUR/USD': 'SELL', 'USD/JPY': 'BUY'}


class MacroNewsEngine:
    """Institutional Macro News Alpha Engine with point-in-time consensus surprise scoring."""

    def __init__(self, db_url: str | None = None) -> None:
        self.engine = create_database_engine(db_url)

    def calculate_surprise(
        self,
        event_key: str,
        actual: float,
        forecast: float,
        sigma_error: float | None = None,
    ) -> float:
        """Calculate normalized Z-score surprise S_t = (A_t - F_t) / sigma_error."""
        sigma = sigma_error or DEFAULT_SIGMA_ERROR.get(event_key.upper(), 0.20)
        if sigma <= 0:
            sigma = 0.20
        surprise = (actual - forecast) / sigma
        return round(surprise, 4)

    def get_asset_sensitivity(
        self, event_key: str, surprise_z_score: float
    ) -> tuple[str, dict[str, str]]:
        """Map surprise score to directional currency vectors and affected trading pairs.

        Returns (macro_bias, {symbol: 'BUY' | 'SELL' | 'NEUTRAL'}).
        """
        # Directional threshold: |S_t| < 0.75 is deemed priced-in
        if abs(surprise_z_score) < 0.75:
            return "NEUTRAL", {
                "EUR/USD": "NEUTRAL",
                "GBP/USD": "NEUTRAL",
                "USD/JPY": "NEUTRAL",
                "XAU/USD": "NEUTRAL",
            }

        key = event_key.upper()
        # US Releases (NFP, CPI, Fed Rate, Retail Sales)
        if any(us_key in key for us_key in ("US_", "CPI", "NFP", "FOMC", "FED", "PAYROLL")):
            usd_bullish = surprise_z_score > 0
            bias = "USD_BULLISH" if usd_bullish else "USD_BEARISH"
            signals = {
                "EUR/USD": "SELL" if usd_bullish else "BUY",
                "GBP/USD": "SELL" if usd_bullish else "BUY",
                "USD/JPY": "BUY" if usd_bullish else "SELL",
                "XAU/USD": "SELL" if usd_bullish else "BUY",
            }
            return bias, signals

        # Eurozone Releases
        if any(eu_key in key for eu_key in ("EU_", "ECB", "GERMAN")):
            eur_bullish = surprise_z_score > 0
            bias = "EUR_BULLISH" if eur_bullish else "EUR_BEARISH"
            return bias, {"EUR/USD": "BUY" if eur_bullish else "SELL"}

        # UK Releases
        if any(uk_key in key for uk_key in ("UK_", "BOE", "BRITISH")):
            gbp_bullish = surprise_z_score > 0
            bias = "GBP_BULLISH" if gbp_bullish else "GBP_BEARISH"
            return bias, {"GBP/USD": "BUY" if gbp_bullish else "SELL"}

        # Default Neutral
        return "NEUTRAL", {}

    def get_polymarket_sentiment(self, topic: str = "fed rate") -> dict[str, Any]:
        """Harvest real-money crowd prediction market odds from Polymarket via last30days engine."""
        try:
            from quantara.factory.tool_bridge import AlphaFactoryToolBridge
            bridge = AlphaFactoryToolBridge()
            res = bridge.run_last30days_research(
                topic=topic,
                sources=["polymarket"],
                quick=True,
                emit="json",
            )
            data = res.get("data")
            if not data and "output" in res:
                txt = res["output"]
                s_idx = txt.find("{")
                e_idx = txt.rfind("}")
                if s_idx != -1 and e_idx != -1:
                    data = json.loads(txt[s_idx : e_idx + 1])

            if not data or "results" not in data:
                return {
                    "topic": topic,
                    "crowd_bias": "NEUTRAL",
                    "confidence": 0.0,
                    "total_volume_usd": 0.0,
                    "total_liquidity_usd": 0.0,
                    "markets": [],
                }

            results = data.get("results", [])
            total_vol = 0.0
            total_liq = 0.0
            hawkish_weight = 0.0
            dovish_weight = 0.0

            extracted_markets = []
            for item in results:
                title = item.get("title", "")
                summary = item.get("summary", "")
                eng = item.get("engagement", {})
                vol = float(eng.get("volume", 0.0))
                liq = float(eng.get("liquidity", 0.0))
                total_vol += vol
                total_liq += liq

                weight = vol + (liq * 2.0)
                summary_lower = summary.lower()
                title_lower = title.lower()

                # Score direction from Polymarket trends and market titles
                if "hike" in title_lower or "higher" in title_lower or "no cut" in title_lower:
                    if "up" in summary_lower:
                        hawkish_weight += weight
                    elif "down" in summary_lower:
                        dovish_weight += weight
                elif "cut" in title_lower or "lower" in title_lower:
                    if "up" in summary_lower:
                        dovish_weight += weight
                    elif "down" in summary_lower:
                        hawkish_weight += weight

                extracted_markets.append({
                    "title": title,
                    "summary": summary,
                    "url": item.get("url", ""),
                    "volume_usd": vol,
                    "liquidity_usd": liq,
                })

            net_weight = hawkish_weight + dovish_weight
            if net_weight > 0:
                hawkish_pct = hawkish_weight / net_weight
                if hawkish_pct >= 0.60:
                    crowd_bias = "HAWKISH"
                elif hawkish_pct <= 0.40:
                    crowd_bias = "DOVISH"
                else:
                    crowd_bias = "NEUTRAL"
                confidence = round(abs(hawkish_pct - 0.5) * 2.0, 3)
            else:
                crowd_bias = "NEUTRAL"
                confidence = 0.0

            return {
                "topic": topic,
                "crowd_bias": crowd_bias,
                "confidence": confidence,
                "total_volume_usd": total_vol,
                "total_liquidity_usd": total_liq,
                "markets": extracted_markets,
            }
        except Exception as e:
            logger.warning("Failed to fetch Polymarket sentiment for %s: %s", topic, e)
            return {
                "topic": topic,
                "crowd_bias": "NEUTRAL",
                "confidence": 0.0,
                "total_volume_usd": 0.0,
                "total_liquidity_usd": 0.0,
                "markets": [],
            }

    def get_bayesian_macro_bias(
        self,
        event_key: str,
        actual: float,
        forecast: float,
        topic: str | None = None,
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
        """Compute Bayesian-updated macro bias combining point-in-time consensus surprises with Polymarket crowd odds.

        Returns (macro_bias, affected_instruments, metadata).
        """
        surprise_z = self.calculate_surprise(event_key, actual, forecast)
        standard_bias, signals = self.get_asset_sensitivity(event_key, surprise_z)

        # Query real-money crowd prediction market
        query_topic = topic or ("fed rate" if "US" in event_key.upper() else "interest rate")
        crowd_intel = self.get_polymarket_sentiment(query_topic)

        # Bayesian confirmation adjustment
        crowd_bias = crowd_intel.get("crowd_bias", "NEUTRAL")
        confidence = float(crowd_intel.get("confidence", 0.0))

        # Check alignment:
        # If USD release and surprise > 0 (USD bullish) and Polymarket is HAWKISH -> high conviction
        aligned = (
            (standard_bias == "USD_BULLISH" and crowd_bias == "HAWKISH")
            or (standard_bias == "USD_BEARISH" and crowd_bias == "DOVISH")
        )
        opposing = (
            (standard_bias == "USD_BULLISH" and crowd_bias == "DOVISH")
            or (standard_bias == "USD_BEARISH" and crowd_bias == "HAWKISH")
        )

        effective_bias = standard_bias
        effective_signals = dict(signals)

        if aligned:
            conviction = "HIGH_CONFIRMATION"
        elif opposing and confidence >= 0.5:
            conviction = "DIVERGENCE_CROWD_EXHAUSTION"
            # If divergence is severe, neutralize trade signals to prevent 'buy the rumor sell the news' bull traps
            if abs(surprise_z) < 1.5:
                effective_bias = "NEUTRAL"
                effective_signals = {k: "NEUTRAL" for k in effective_signals}
        else:
            conviction = "STANDARD"

        meta = {
            "surprise_z_score": surprise_z,
            "standard_bias": standard_bias,
            "crowd_bias": crowd_bias,
            "crowd_confidence": confidence,
            "conviction": conviction,
            "polymarket_intel": crowd_intel,
        }
        return effective_bias, effective_signals, meta

    def check_spread_normalization_gate(
        self,
        symbol: str,
        current_spread: float,
        multiplier_limit: float = 1.8,
        crowd_vol_shock: bool = False,
    ) -> tuple[bool, str]:
        """Check if toxic ECN broker spreads have normalized back to baseline.

        Rule: Execution permitted if and only if Current_Spread <= Baseline * multiplier_limit.
        If crowd_vol_shock is active, tightens limit to protect from post-release slippage.
        """
        baseline = BASELINE_SPREADS.get(symbol, 1.0)
        effective_limit = min(multiplier_limit, 1.4) if crowd_vol_shock else multiplier_limit
        max_allowed = baseline * effective_limit
        if current_spread <= max_allowed:
            return (
                True,
                f"Spread normal ({current_spread:.2f} <= max {max_allowed:.2f}, baseline {baseline:.2f})",
            )
        return (
            False,
            f"Spread blown out ({current_spread:.2f} > max {max_allowed:.2f}, baseline {baseline:.2f})",
        )

    def get_upcoming_macro_events(
        self,
        lookahead_hours: int = 72,
        min_importance: str = "HIGH",
    ) -> list[dict[str, Any]]:
        """Retrieve upcoming scheduled macroeconomic calendar releases."""
        import time as _t
        now_ts = _t.time()
        if hasattr(self, "_cached_events") and (now_ts - getattr(self, "_last_events_fetch", 0) < 300.0):
            return self._cached_events

        stmt = text(
            """
            SELECT id, event_key, country_code, title, importance, event_time,
                   forecast_value, previous_value, metadata
            FROM research.macro_events
            WHERE event_time >= NOW() - INTERVAL '2 hours'
              AND event_time <= NOW() + (:hours * INTERVAL '1 hour')
            ORDER BY event_time ASC
            LIMIT 50;
            """
        )
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(stmt, {"hours": lookahead_hours}).mappings().fetchall()
                events = [dict(row) for row in rows]
                if len(events) < 3 and not getattr(self, "_seed_attempted", False):
                    self._seed_attempted = True
                    try:
                        self.ensure_rolling_calendar(days_ahead=14)
                        rows2 = conn.execute(stmt, {"hours": lookahead_hours}).mappings().fetchall()
                        events = [dict(row) for row in rows2]
                    except Exception as s_err:
                        logger.debug("Rolling calendar seed failed (will not retry repeatedly): %s", s_err)
                self._cached_events = events
                self._last_events_fetch = now_ts
                return events
        except Exception as e:
            logger.warning("Failed to fetch upcoming macro events from db: %s", e)
            self._cached_events = []
            self._last_events_fetch = now_ts
            return []

    def ensure_rolling_calendar(self, days_ahead: int = 14) -> int:
        """Seed rolling 14-day institutional macro calendar into research.macro_events."""
        now = datetime.now(UTC)
        source_id = "b0000000-0000-4000-8000-000000000001"
        schema_version_id = "e6aaf3ed-1a92-482c-b3de-ee904bff53f9"

        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO market.data_sources (
                        id, code, name, source_type, license_reference, active, created_at
                    ) VALUES (
                        :id, 'MACRO_CALENDAR', 'Global Macro Calendar Feed', 'CALENDAR', 'INTERNAL', true, NOW()
                    ) ON CONFLICT (id) DO NOTHING;
                    """
                ),
                {"id": source_id},
            )

        recurring_events = [
            {"event_key": "US_CPI_YOY", "country_code": "US", "title": "US Consumer Price Index (YoY)", "importance": "HIGH", "day_offset": 1, "hour": 13, "minute": 30, "forecast": "2.9%", "previous": "3.1%"},
            {"event_key": "US_FOMC_RATE", "country_code": "US", "title": "Federal Reserve FOMC Rate Decision", "importance": "HIGH", "day_offset": 2, "hour": 19, "minute": 0, "forecast": "4.75%", "previous": "5.00%"},
            {"event_key": "UK_BOE_RATE", "country_code": "GB", "title": "Bank of England MPC Rate Decision", "importance": "HIGH", "day_offset": 3, "hour": 12, "minute": 0, "forecast": "4.75%", "previous": "5.00%"},
            {"event_key": "EU_ECB_RATE", "country_code": "EU", "title": "ECB Interest Rate Decision", "importance": "HIGH", "day_offset": 4, "hour": 13, "minute": 15, "forecast": "3.25%", "previous": "3.50%"},
            {"event_key": "US_NFP", "country_code": "US", "title": "US Non-Farm Payrolls", "importance": "HIGH", "day_offset": 5, "hour": 13, "minute": 30, "forecast": "175K", "previous": "150K%"},
            {"event_key": "JP_BOJ_RATE", "country_code": "JP", "title": "Bank of Japan Monetary Policy Decision", "importance": "HIGH", "day_offset": 6, "hour": 3, "minute": 0, "forecast": "0.25%", "previous": "0.25%"},
            {"event_key": "US_RETAIL_SALES", "country_code": "US", "title": "US Retail Sales (MoM)", "importance": "HIGH", "day_offset": 7, "hour": 13, "minute": 30, "forecast": "0.4%", "previous": "0.1%"},
            {"event_key": "US_GDP_ANNUAL", "country_code": "US", "title": "US Gross Domestic Product (Annualized)", "importance": "HIGH", "day_offset": 9, "hour": 13, "minute": 30, "forecast": "2.8%", "previous": "3.0%"},
            {"event_key": "US_ISM_PMI", "country_code": "US", "title": "US ISM Manufacturing PMI", "importance": "HIGH", "day_offset": 11, "hour": 15, "minute": 0, "forecast": "49.5", "previous": "48.5"},
            {"event_key": "UK_CPI_YOY", "country_code": "GB", "title": "UK Consumer Price Index (YoY)", "importance": "HIGH", "day_offset": 12, "hour": 7, "minute": 0, "forecast": "2.2%", "previous": "2.5%"},
            {"event_key": "EU_CPI_YOY", "country_code": "EU", "title": "Eurozone Harmonised Index of Consumer Prices", "importance": "HIGH", "day_offset": 13, "hour": 10, "minute": 0, "forecast": "2.0%", "previous": "2.2%"},
        ]

        stmt = text(
            """
            INSERT INTO research.macro_events (
                id, source_id, event_key, country_code, title, importance, event_time,
                availability_time, ingestion_time, schema_version_id, forecast_value, previous_value,
                license_reference, metadata
            ) VALUES (
                gen_random_uuid(), :source_id, :event_key, :country_code, :title, :importance,
                :event_time, NOW(), NOW(), :schema_version_id, :forecast_value, :previous_value,
                'INTERNAL', '{}'::jsonb
            );
            """
        )

        seeded = 0
        with self.engine.begin() as conn:
            for ev in recurring_events:
                ev_time = (now + timedelta(days=ev["day_offset"])).replace(
                    hour=ev["hour"], minute=ev["minute"], second=0, microsecond=0
                )
                # Check if already scheduled within 24h of this time
                check = conn.execute(
                    text("SELECT 1 FROM research.macro_events WHERE event_key = :key AND event_time >= :start_t AND event_time <= :end_t;"),
                    {"key": ev["event_key"], "start_t": ev_time - timedelta(hours=24), "end_t": ev_time + timedelta(hours=24)},
                ).fetchone()
                if not check:
                    ev_params = {
                        "source_id": source_id,
                        "schema_version_id": schema_version_id,
                        "event_key": ev["event_key"],
                        "country_code": ev["country_code"],
                        "title": ev["title"],
                        "importance": ev["importance"],
                        "event_time": ev_time,
                        "forecast_value": ev["forecast"],
                        "previous_value": ev["previous"],
                    }
                    conn.execute(stmt, ev_params)
                    seeded += 1
        return seeded

    def seed_institutional_calendar(self) -> int:
        """Seed high-impact recurring macro events into research.macro_events."""
        return self.ensure_rolling_calendar(days_ahead=14)
