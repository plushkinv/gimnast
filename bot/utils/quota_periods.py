"""UTC quota boundaries anchored to the original entitlement start."""

from __future__ import annotations

from calendar import monthrange
from datetime import datetime, timedelta, timezone


def next_quota_reset(
    anchor: datetime, period: str, *, now: datetime | None = None
) -> datetime | None:
    """Return the next boundary without visiting every missed period.

    A short month clamps only that occurrence, never the original day.
    Lifetime and term entitlements have no recurring reset.
    """
    if period not in {"day", "month"}:
        return None
    anchor = anchor.astimezone(timezone.utc).replace(microsecond=0)
    current = max(anchor, (now or anchor).astimezone(timezone.utc))
    if period == "day":
        elapsed = (current - anchor) // timedelta(days=1)
        return anchor + timedelta(days=elapsed + 1)

    elapsed = (current.year - anchor.year) * 12 + current.month - anchor.month

    def boundary(months: int) -> datetime:
        year, month_index = divmod(anchor.year * 12 + anchor.month - 1 + months, 12)
        month = month_index + 1
        return anchor.replace(
            year=year, month=month, day=min(anchor.day, monthrange(year, month)[1])
        )

    candidate = boundary(elapsed)
    return boundary(elapsed + 1) if candidate <= current else candidate
