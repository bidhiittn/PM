"""
engine/market_clock.py
=======================
US equity-market session state in Eastern Time, for the data-freshness badge.

PRE 04:00-09:30, REGULAR 09:30-16:00, AFTER 16:00-20:00, CLOSED otherwise,
weekends and NYSE holidays. Early-close days end the regular session at 13:00.

The 2026 holiday table is hard-coded from the published NYSE calendar and
must be re-checked against the exchange (or replaced by the live calendar
adapter) before relying on it for any other year.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

HOLIDAYS = {
    2026: {date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3),
           date(2026, 5, 25), date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7),
           date(2026, 11, 26), date(2026, 12, 25)},
}
EARLY_CLOSE = {2026: {date(2026, 11, 27), date(2026, 12, 24)}}


@dataclass(frozen=True)
class Session:
    state: str            # "PRE" | "REGULAR" | "AFTER" | "CLOSED"
    label: str
    et_time: datetime
    reason: str = ""      # why CLOSED (weekend/holiday), if known


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in HOLIDAYS.get(d.year, set())


def session_state(now: datetime | None = None) -> Session:
    now = now or datetime.now(timezone.utc)
    et = now.astimezone(ET)
    d, t = et.date(), et.time()
    if d.weekday() >= 5:
        return Session("CLOSED", "Closed", et, "weekend")
    if d in HOLIDAYS.get(d.year, set()):
        return Session("CLOSED", "Closed", et, "holiday")
    close = time(13, 0) if d in EARLY_CLOSE.get(d.year, set()) else time(16, 0)
    if time(4, 0) <= t < time(9, 30):
        return Session("PRE", "Pre-market", et)
    if time(9, 30) <= t < close:
        return Session("REGULAR", "Regular session", et)
    if close <= t < time(20, 0):
        return Session("AFTER", "After-hours", et)
    return Session("CLOSED", "Closed", et)
