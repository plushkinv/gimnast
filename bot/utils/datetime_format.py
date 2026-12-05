"""Formatting UTC dates from SQLite to display in the bot's time zone."""
from __future__ import annotations

from datetime import datetime, timezone, tzinfo
from typing import Any, Optional
from zoneinfo import ZoneInfo

from bot.services.locale import DEFAULT_TIMEZONE, installation_timezone, normalize_iana_timezone

def _timezone_from_setting(value: str) -> tzinfo:
    """Resolve IANA timezone names with the same UTC fallback as locale policy."""
    return ZoneInfo(normalize_iana_timezone(value, default=DEFAULT_TIMEZONE))


def get_display_tzinfo() -> tzinfo:
    """Use the canonical installation preference for unscoped display."""
    return _timezone_from_setting(installation_timezone())


def _parse_utc_datetime(value: Any, *, timezone_name: str | None = None) -> Optional[datetime]:
    if value is None or value == '':
        return None

    if isinstance(value, datetime):
        dt = value
    else:
        raw = str(value).strip()
        if not raw:
            return None
        try:
            dt = datetime.fromisoformat(raw.replace('Z', '+00:00'))
        except ValueError:
            return None

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    display_zone = _timezone_from_setting(timezone_name) if timezone_name else get_display_tzinfo()
    return dt.astimezone(display_zone)


def format_datetime_for_display(value: Any, fallback: str = '—', *, timezone_name: str | None = None) -> str:
    """Formats the date and time from UTC to the display time zone."""
    dt = _parse_utc_datetime(value, timezone_name=timezone_name)
    if dt is None:
        return fallback if value is None or value == '' else str(value)
    return dt.strftime('%Y-%m-%d %H:%M:%S')


def format_date_for_display(value: Any, fallback: str = '—', *, timezone_name: str | None = None) -> str:
    """Formats only the date after converting UTC to the display time zone."""
    dt = _parse_utc_datetime(value, timezone_name=timezone_name)
    if dt is None:
        return fallback if value is None or value == '' else str(value)
    return dt.strftime('%Y-%m-%d')
