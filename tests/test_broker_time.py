"""Tests for MT5 broker server timezone handling and DST transitions."""

from datetime import UTC, datetime, timedelta

from quantara.market_data.broker_time import (
    broker_time_to_utc,
    get_broker_utc_offset,
    utc_to_broker_epoch,
)


def test_winter_standard_time_offset():
    """During winter (January), Vantage MT5 server is UTC+2."""
    dt_winter = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)
    offset = get_broker_utc_offset(dt_winter)
    assert offset == timedelta(hours=2)

    broker_epoch = utc_to_broker_epoch(dt_winter)
    # 12:00 UTC should map to 14:00 broker time
    broker_naive = datetime.fromtimestamp(broker_epoch, tz=UTC).replace(tzinfo=None)
    assert broker_naive.hour == 14
    assert broker_naive.minute == 0

    reconstructed_utc = broker_time_to_utc(broker_epoch)
    assert reconstructed_utc == dt_winter


def test_summer_daylight_time_offset():
    """During summer (July), Vantage MT5 server is UTC+3."""
    dt_summer = datetime(2026, 7, 15, 12, 0, 0, tzinfo=UTC)
    offset = get_broker_utc_offset(dt_summer)
    assert offset == timedelta(hours=3)

    broker_epoch = utc_to_broker_epoch(dt_summer)
    # 12:00 UTC should map to 15:00 broker time
    broker_naive = datetime.fromtimestamp(broker_epoch, tz=UTC).replace(tzinfo=None)
    assert broker_naive.hour == 15
    assert broker_naive.minute == 0

    reconstructed_utc = broker_time_to_utc(broker_epoch)
    assert reconstructed_utc == dt_summer


def test_spring_forward_dst_transition():
    """In 2026, US Spring Forward is Sunday, March 8 at 02:00 US Eastern (07:00 UTC)."""
    # 1 hour before transition: 2026-03-08 06:00:00 UTC -> Standard Time (UTC+2)
    before_dst = datetime(2026, 3, 8, 6, 0, 0, tzinfo=UTC)
    assert get_broker_utc_offset(before_dst) == timedelta(hours=2)
    b_epoch_before = utc_to_broker_epoch(before_dst)
    assert broker_time_to_utc(b_epoch_before) == before_dst

    # 1 hour after transition: 2026-03-08 08:00:00 UTC -> Daylight Time (UTC+3)
    after_dst = datetime(2026, 3, 8, 8, 0, 0, tzinfo=UTC)
    assert get_broker_utc_offset(after_dst) == timedelta(hours=3)
    b_epoch_after = utc_to_broker_epoch(after_dst)
    assert broker_time_to_utc(b_epoch_after) == after_dst


def test_fall_back_dst_transition():
    """In 2026, US Fall Back is Sunday, November 1 at 02:00 US Eastern (06:00 UTC)."""
    # 1 hour before transition: 2026-11-01 05:00:00 UTC -> Daylight Time (UTC+3)
    before_dst = datetime(2026, 11, 1, 5, 0, 0, tzinfo=UTC)
    assert get_broker_utc_offset(before_dst) == timedelta(hours=3)
    b_epoch_before = utc_to_broker_epoch(before_dst)
    assert broker_time_to_utc(b_epoch_before) == before_dst

    # 2 hours after transition: 2026-11-01 08:00:00 UTC -> Standard Time (UTC+2)
    after_dst = datetime(2026, 11, 1, 8, 0, 0, tzinfo=UTC)
    assert get_broker_utc_offset(after_dst) == timedelta(hours=2)
    b_epoch_after = utc_to_broker_epoch(after_dst)
    assert broker_time_to_utc(b_epoch_after) == after_dst


def test_real_world_broker_tick_conversion():
    """Verify conversion of an actual broker tick observed on 2026-11-24."""
    # Given a broker tick at 06:10:02 server time (epoch 1795500602)
    broker_epoch = 1795500602
    utc_dt = broker_time_to_utc(broker_epoch)
    # Because November 24 is winter (UTC+2), broker 06:10:02 must be 04:10:02 UTC
    assert utc_dt.year == 2026
    assert utc_dt.month == 11
    assert utc_dt.day == 24
    assert utc_dt.hour == 4
    assert utc_dt.minute == 10
    assert utc_dt.second == 2
    assert utc_dt.tzinfo == UTC
