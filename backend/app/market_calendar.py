"""ASX cash market closures, excluding early closes and settlement-only holidays.

https://www.asx.com.au/markets/market-resources/trading-hours-calendar/cash-market-trading-hours/trading-calendar
"""
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

_CLOSED = {
    date.fromisoformat(s) for s in (
        "2026-01-01", "2026-01-26", "2026-04-03", "2026-04-06", "2026-06-08",
        "2026-12-25", "2026-12-28", "2027-01-01", "2027-01-26", "2027-03-26",
        "2027-03-29", "2027-06-14", "2027-12-27", "2027-12-28",
    )
}


def asx_open(day: date) -> bool:
    return day.weekday() < 5 and day not in _CLOSED


def us_completed_weekday(now: datetime | None = None) -> date:
    # At the scheduled Sydney close, US ETFs have not traded that date yet.
    eastern = ZoneInfo("America/New_York")
    local = now.astimezone(eastern) if now else datetime.now(eastern)
    day = local.date()
    if local.time() < time(18):
        day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day
