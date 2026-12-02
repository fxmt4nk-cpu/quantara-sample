"""Unit tests for Phase 8 - Reliability watchdog, alert rate-limiting, and digest buffering."""

from __future__ import annotations

import time

from quantara.factory.watchdog import (
    FactoryReliabilityWatchdog,
    HourlyDigestBuffer,
)


def test_hourly_digest_buffer_accumulation_and_dispatch() -> None:
    buffer = HourlyDigestBuffer(interval_seconds=1.0)
    assert not buffer.should_dispatch()

    buffer.record_sprint(
        sprint_id=1,
        symbol="EUR/USD",
        timeframe="15m",
        theme="LONDON_SWEEP",
        verdict="FAILED_WFO_DECAY",
        is_promoted=False,
    )
    buffer.record_sprint(
        sprint_id=2,
        symbol="GBP/USD",
        timeframe="15m",
        theme="SESSION_EXHAUSTION",
        verdict="PROMOTED",
        is_promoted=True,
    )

    # Before interval: should not dispatch
    assert not buffer.should_dispatch()

    # Fast forward time
    buffer.last_dispatched = time.time() - 2.0
    assert buffer.should_dispatch()

    msg = buffer.generate_digest_message()
    assert "Hourly Sprint Digest" in msg
    assert "Total Sprints:</b> 2" in msg
    assert "Promoted:</b> 1" in msg
    assert "EUR/USD" in msg and "GBP/USD" in msg

    # Buffer should be reset
    assert len(buffer.entries) == 0
    assert not buffer.should_dispatch()


def test_watchdog_should_send_instant_alert_filtering() -> None:
    watchdog = FactoryReliabilityWatchdog()

    # 1. Promotion triggers instant alert
    should_send, reason = watchdog.should_send_instant_alert(is_promoted=True, outcome_class="PROMOTED")
    assert should_send is True
    assert reason == "PROMOTION_CHAMPION"

    # 2. Critical failures trigger instant alert
    should_send, reason = watchdog.should_send_instant_alert(is_promoted=False, outcome_class="SPRINT_ERROR")
    assert should_send is True
    assert "SYSTEM_FAILURE" in reason

    should_send, reason = watchdog.should_send_instant_alert(is_promoted=False, outcome_class="DATA_ERROR")
    assert should_send is True

    # 3. Near-miss (>= 4 gates passed) triggers instant alert
    should_send, reason = watchdog.should_send_instant_alert(
        is_promoted=False, outcome_class="WFO_DECAY", gates_passed=4
    )
    assert should_send is True
    assert reason == "NEAR_MISS_HIGH_POTENTIAL"

    # 4. Routine rejection (e.g. 2 gates passed) does NOT trigger instant alert
    should_send, reason = watchdog.should_send_instant_alert(
        is_promoted=False, outcome_class="WFO_DECAY", gates_passed=2
    )
    assert should_send is False
    assert reason == "ROUTINE_REJECTION"


def test_watchdog_llm_failure_rate_tracking() -> None:
    watchdog = FactoryReliabilityWatchdog()

    # 4 successes, 2 failures -> 2/6 = 33.3%
    for _ in range(4):
        watchdog.record_llm_call(is_success=True)
    for _ in range(2):
        watchdog.record_llm_call(is_success=False)

    rate = watchdog.get_llm_failure_rate()
    assert round(rate, 2) == 0.33

    # Add 4 more failures -> 6/10 = 60.0%
    for _ in range(4):
        watchdog.record_llm_call(is_success=False)

    rate_high = watchdog.get_llm_failure_rate()
    assert rate_high == 0.60


def test_watchdog_error_backoff_and_reset() -> None:
    watchdog = FactoryReliabilityWatchdog()

    # Consecutive errors increase backoff
    err1 = RuntimeError("Simulated failure 1")
    code1, delay1 = watchdog.record_error_and_get_backoff(err1)
    assert "SPRINT_ERROR_" in code1
    assert delay1 == 2.0

    err2 = ValueError("Simulated failure 2")
    code2, delay2 = watchdog.record_error_and_get_backoff(err2)
    assert delay2 == 4.0

    # Success resets backoff
    watchdog.record_success()
    assert watchdog.consecutive_errors == 0
