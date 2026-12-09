from datetime import datetime, timezone

from engine.market_clock import is_trading_day, session_state


def utc(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=timezone.utc)


def test_regular_pre_after_closed_winter():           # EST = UTC-5
    assert session_state(utc(2026, 12, 9, 14, 29)).state == "PRE"       # 09:29 ET
    assert session_state(utc(2026, 12, 9, 14, 30)).state == "REGULAR"   # 09:30 ET
    assert session_state(utc(2026, 12, 9, 21, 0)).state == "AFTER"      # 16:00 ET
    assert session_state(utc(2026, 12, 10, 1, 30)).state == "CLOSED"    # 20:30 ET


def test_dst_summer_offsets():                         # EDT = UTC-4
    assert session_state(utc(2026, 7, 8, 13, 30)).state == "REGULAR"


def test_weekend_holiday_and_early_close():
    assert session_state(utc(2026, 12, 12, 15)).reason == "weekend"
    assert session_state(utc(2026, 12, 25, 15)).reason == "holiday"
    assert session_state(utc(2026, 11, 27, 18, 0)).state == "AFTER"     # 13:00 ET early close
    assert not is_trading_day(utc(2026, 11, 26, 15).date()) and is_trading_day(utc(2026, 11, 27, 15).date())
