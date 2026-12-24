"""All timestamps are stored as naive UTC so Postgres and SQLite behave the same. Users see Indian time."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

INDIA = timezone(timedelta(hours=5, minutes=30))  # every city of Twiggy is in India, which has one time zone and no summer time


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def iso(value: datetime | None) -> str | None:
    """A stored timestamp as Indian time with its offset, such as 2026-12-25T19:30:00+05:30.

    Assistants read the clock time out to the user as it stands. With UTC, a real model announced a delivery at "22:47 IST".
    """
    if value is None:
        return None
    return value.replace(microsecond=0, tzinfo=UTC).astimezone(INDIA).isoformat()
