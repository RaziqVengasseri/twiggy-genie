"""All timestamps are stored as naive UTC so Postgres and SQLite behave the same."""

from __future__ import annotations

from datetime import UTC, datetime


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def iso(value: datetime | None) -> str | None:
    """Serialise a naive-UTC timestamp with an explicit Z so clients read it as UTC."""
    if value is None:
        return None
    return value.replace(microsecond=0).isoformat() + "Z"
