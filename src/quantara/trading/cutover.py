"""Cutover constants and evidence for Gate 2 live feed transition (ADR-35)."""

from datetime import UTC, datetime

# Live feed cutover timestamp:
# Established at 2026-11-21 06:50:47 UTC when commit 70427ce0 was committed
# and deployed with quantara-paper-pipeline.service running in continuous LIVE_FEED mode
# over SSH tunnel to Vantage MT5 demo bridge (127.0.0.1:8002).
# All 201 executions recorded prior to this timestamp belong to the historical parquet replay era.
LIVE_FEED_CUTOVER_TIMESTAMP = datetime(2026, 11, 21, 6, 50, 47, tzinfo=UTC)

VALID_DATA_MODES = ("LIVE_FEED", "HISTORICAL_REPLAY", "UNKNOWN")
