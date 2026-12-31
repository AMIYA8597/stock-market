"""Canonical market status, trading calendar, and NSE/BSE holiday service.

Replaces duplicate market-hours checks previously spread across
``app/services/market_status.py``, ``app/data_platform/calendar.py``, and
``app/websocket/price_ticker.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

_SOURCE_STATIC = "static_calendar"
_SOURCE_PROVIDER = "holiday_provider"

# Fixed & published NSE trading holidays (2026-2028).
# Call ``set_holiday_provider(...)`` to plug in a DB-backed MarketCalendar lookup.
NSE_HOLIDAYS: dict[date, str] = {
    # 2026
    date(2026, 1, 26): "Republic Day",
    date(2026, 3, 3): "Holi",
    date(2026, 3, 26): "Shri Ram Navami",
    date(2026, 3, 31): "Shri Mahavir Jayanti",
    date(2026, 4, 3): "Good Friday",
    date(2026, 4, 14): "Dr. Baba Saheb Ambedkar Jayanti",
    date(2026, 5, 1): "Maharashtra Day",
    date(2026, 5, 28): "Bakri Id",
    date(2026, 6, 26): "Muharram",
    date(2026, 8, 15): "Independence Day",
    date(2026, 9, 14): "Ganesh Chaturthi",
    date(2026, 10, 2): "Mahatma Gandhi Jayanti",
    date(2026, 10, 20): "Dussehra",
    date(2026, 11, 8): "Diwali Laxmi Pujan",
    date(2026, 11, 10): "Diwali Balipratipada",
    date(2026, 11, 24): "Prakash Gurpurb Sri Guru Nanak Dev",
    date(2026, 12, 25): "Christmas",
    # 2027 (fixed national holidays + standard NSE lunar-calendar observances)
    date(2027, 1, 26): "Republic Day",
    date(2027, 3, 22): "Holi",
    date(2027, 3, 26): "Good Friday",
    date(2027, 4, 14): "Dr. Baba Saheb Ambedkar Jayanti",
    date(2027, 4, 15): "Shri Ram Navami",
    date(2027, 5, 1): "Maharashtra Day",
    date(2027, 5, 17): "Bakri Id",
    date(2027, 8, 15): "Independence Day",
    date(2027, 9, 4): "Ganesh Chaturthi",
    date(2027, 10, 2): "Mahatma Gandhi Jayanti",
    date(2027, 10, 9): "Dussehra",
    date(2027, 10, 29): "Diwali Laxmi Pujan",
    date(2027, 11, 14): "Guru Nanak Jayanti",
    date(2027, 12, 25): "Christmas",
    # 2028 (fixed national holidays + standard NSE calendar observances)
    date(2028, 1, 26): "Republic Day",
    date(2028, 3, 11): "Holi",
    date(2028, 4, 14): "Good Friday / Ambedkar Jayanti",
    date(2028, 5, 1): "Maharashtra Day",
    date(2028, 8, 15): "Independence Day",
    date(2028, 10, 2): "Mahatma Gandhi Jayanti",
    date(2028, 10, 17): "Diwali Laxmi Pujan",
    date(2028, 12, 25): "Christmas",
}

_EXTENDED_FIXED_HOLIDAYS: tuple[tuple[int, int], ...] = (
    (1, 26),   # Republic Day
    (5, 1),    # Maharashtra Day
    (8, 15),   # Independence Day
    (10, 2),   # Mahatma Gandhi Jayanti
    (12, 25),  # Christmas
)


class MarketStatusService:
    """Canonical NSE/BSE market hours, session bounds, and holiday calendar."""

    IST = ZoneInfo("Asia/Kolkata")
    PRE_OPEN_TIME = time(9, 0)
    MARKET_OPEN_TIME = time(9, 15)
    MARKET_CLOSE_TIME = time(15, 30)

    _holiday_provider: Callable[[str, date], bool | None] | None = None

    def __init__(self) -> None:
        self.ist = self.IST

    @classmethod
    def set_holiday_provider(
        cls, provider: Callable[[str, date], bool | None] | None
    ) -> None:
        """Register an optional external (e.g. DB/API-backed) holiday lookup."""
        cls._holiday_provider = provider

    @classmethod
    def is_holiday(cls, dt: date, exchange: str = "XNSE") -> bool:
        if dt.weekday() >= 5:
            return True
        if cls._holiday_provider is not None:
            result = cls._holiday_provider(exchange, dt)
            if result is not None:
                return bool(result)
        if dt in NSE_HOLIDAYS:
            return True
        if dt.year > 2028 and (dt.month, dt.day) in _EXTENDED_FIXED_HOLIDAYS:
            return True
        return False

    @classmethod
    def is_trading_day(cls, exchange: str, check_date: date) -> bool:
        norm = (exchange or "XNSE").upper()
        if norm not in {"XNSE", "XBOM", "NSE", "BSE"}:
            return check_date.weekday() < 5
        return not cls.is_holiday(check_date, exchange=norm)

    @classmethod
    def session_bounds(
        cls, exchange: str, check_date: date
    ) -> tuple[datetime, datetime, datetime] | None:
        """Return ``(pre_open, open, close)`` as IST timezone-aware datetimes."""
        if not cls.is_trading_day(exchange, check_date):
            return None
        return (
            datetime.combine(check_date, cls.PRE_OPEN_TIME, tzinfo=cls.IST),
            datetime.combine(check_date, cls.MARKET_OPEN_TIME, tzinfo=cls.IST),
            datetime.combine(check_date, cls.MARKET_CLOSE_TIME, tzinfo=cls.IST),
        )

    @classmethod
    def is_market_hours(cls, now: datetime | None = None, exchange: str = "XNSE") -> bool:
        """Return True when the exchange is currently in its regular trading session."""
        current = (now or datetime.now(cls.IST)).astimezone(cls.IST)
        if not cls.is_trading_day(exchange, current.date()):
            return False
        return cls.MARKET_OPEN_TIME <= current.time() <= cls.MARKET_CLOSE_TIME

    @classmethod
    def market_status(cls, now: datetime | None = None, exchange: str = "XNSE") -> dict[str, Any]:
        """Return structured market state (``pre_open``, ``open``, ``closed``, ``weekend``, ``holiday``)."""
        now_ist = (now or datetime.now(cls.IST)).astimezone(cls.IST)
        today = now_ist.date()
        source = _SOURCE_PROVIDER if cls._holiday_provider is not None else _SOURCE_STATIC

        if not cls.is_trading_day(exchange, today):
            next_day = today + timedelta(days=1)
            while not cls.is_trading_day(exchange, next_day):
                next_day += timedelta(days=1)
            next_open = datetime.combine(next_day, cls.MARKET_OPEN_TIME, tzinfo=cls.IST)
            state = "weekend" if today.weekday() >= 5 else "holiday"
            return {
                "state": state,
                "market_open": False,
                "next_open": next_open.isoformat(),
                "next_close": None,
                "source": source,
            }

        bounds = cls.session_bounds(exchange, today)
        if not bounds:
            return {
                "state": "unknown",
                "market_open": False,
                "next_open": None,
                "next_close": None,
                "source": source,
            }

        pre_open, market_open, market_close = bounds
        if now_ist < pre_open:
            return {
                "state": "closed",
                "market_open": False,
                "next_open": market_open.isoformat(),
                "next_close": market_close.isoformat(),
                "source": source,
            }
        if pre_open <= now_ist < market_open:
            return {
                "state": "pre_open",
                "market_open": False,
                "next_open": market_open.isoformat(),
                "next_close": market_close.isoformat(),
                "source": source,
            }
        if market_open <= now_ist <= market_close:
            return {
                "state": "open",
                "market_open": True,
                "next_open": None,
                "next_close": market_close.isoformat(),
                "source": source,
            }

        next_day = today + timedelta(days=1)
        while not cls.is_trading_day(exchange, next_day):
            next_day += timedelta(days=1)
        next_open = datetime.combine(next_day, cls.MARKET_OPEN_TIME, tzinfo=cls.IST)
        return {
            "state": "closed",
            "market_open": False,
            "next_open": next_open.isoformat(),
            "next_close": None,
            "source": source,
        }

    @classmethod
    def get_status(cls, now: datetime | None = None, exchange: str = "XNSE") -> dict[str, Any]:
        """Backward-compatible status endpoint payload."""
        now_ist = (now or datetime.now(cls.IST)).astimezone(cls.IST)
        info = cls.market_status(now_ist, exchange=exchange)
        if info["market_open"]:
            next_day = now_ist.date() + timedelta(days=1)
            while not cls.is_trading_day(exchange, next_day):
                next_day += timedelta(days=1)
            next_open = datetime.combine(next_day, cls.MARKET_OPEN_TIME, tzinfo=cls.IST).isoformat()
        else:
            next_open = info["next_open"]
        return {
            "market_open": bool(info["market_open"]),
            "state": info["state"],
            "next_open": next_open,
            "next_close": info["next_close"],
            "source": info["source"],
        }


def is_market_hours(now: datetime | None = None, exchange: str = "XNSE") -> bool:
    """Convenience wrapper around ``MarketStatusService.is_market_hours``."""
    return MarketStatusService.is_market_hours(now=now, exchange=exchange)


# Backward-compatible alias for legacy imports
MarketCalendarService = MarketStatusService
