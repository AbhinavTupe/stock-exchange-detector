"""User-provided 2026 NSE/BSE market calendar for the bucket scheduler."""

from datetime import date, timedelta
from pathlib import Path

from telemetry.bucket_analysis import (
    PENDING_SPECIAL_SESSION_DATES,
    record_market_calendar_day,
)

WEEKDAY_HOLIDAYS = {
    date(2026, 1, 15): "MCGM Election Day",
    date(2026, 1, 26): "Republic Day",
    date(2026, 3, 3): "Holi",
    date(2026, 3, 26): "Shri Ram Navami",
    date(2026, 3, 31): "Shri Mahavir Jayanti",
    date(2026, 4, 3): "Good Friday",
    date(2026, 4, 14): "Dr. Baba Saheb Ambedkar Jayanti",
    date(2026, 5, 1): "Maharashtra Day / Buddha Pournima",
    date(2026, 5, 28): "Bakri Id",
    date(2026, 6, 26): "Muharram",
    date(2026, 9, 14): "Ganesh Chaturthi",
    date(2026, 10, 2): "Mahatma Gandhi Jayanti",
    date(2026, 10, 20): "Dussehra",
    date(2026, 11, 10): "Diwali-Balipratipada",
    date(2026, 11, 24): "Prakash Gurpurb Sri Guru Nanak Dev",
    date(2026, 12, 25): "Christmas",
}

WEEKEND_HOLIDAYS = {
    date(2026, 2, 15): "Mahashivratri",
    date(2026, 3, 21): "Id-Ul-Fitr",
    date(2026, 8, 15): "Independence Day",
    date(2026, 11, 8): "Diwali Laxmi Pujan",
}

MUHURAT_TRADING_DATE = next(iter(PENDING_SPECIAL_SESSION_DATES))
MUHURAT_CALENDAR_STATUS = "SPECIAL_SESSION_PENDING_TIMINGS"
CALENDAR_SOURCE = "User-provided verified 2026 NSE/BSE holiday list"


def market_calendar_2026_dates() -> dict[date, bool]:
    """Return explicit project calendar coverage for every 2026 date."""
    calendar: dict[date, bool] = {}
    trading_date = date(2026, 1, 1)
    while trading_date < date(2027, 1, 1):
        calendar[trading_date] = (
            trading_date.weekday() < 5
            and trading_date not in WEEKDAY_HOLIDAYS
            and trading_date not in WEEKEND_HOLIDAYS
            and trading_date != MUHURAT_TRADING_DATE
        )
        trading_date += timedelta(days=1)
    return calendar


def load_2026_market_calendar(database_path: str | Path) -> int:
    """Upsert an explicit record for every 2026 date; unknown years stay closed."""
    calendar = market_calendar_2026_dates()
    imported = 0
    for trading_date, is_trading_day in calendar.items():
        if trading_date == MUHURAT_TRADING_DATE:
            source = (
                f"{MUHURAT_CALENDAR_STATUS}: Muhurat Trading; "
                f"{WEEKEND_HOLIDAYS[trading_date]}"
            )
        elif trading_date in WEEKDAY_HOLIDAYS:
            source = f"{CALENDAR_SOURCE}: {WEEKDAY_HOLIDAYS[trading_date]}"
        elif trading_date in WEEKEND_HOLIDAYS:
            source = f"2026 NSE/BSE weekend holiday: {WEEKEND_HOLIDAYS[trading_date]}"
        elif trading_date.weekday() >= 5:
            source = "2026 NSE/BSE weekend"
        else:
            source = CALENDAR_SOURCE

        record_market_calendar_day(
            database_path,
            trading_date,
            is_trading_day=is_trading_day,
            source=source,
        )
        imported += 1
    return imported
