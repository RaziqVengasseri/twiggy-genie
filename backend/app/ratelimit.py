"""Fixed-window rate limiting stored in Postgres (no Redis or other extra service).

Good enough for a demo's traffic: one row per (bucket, client, minute). The window is coarse,
which is acceptable here; the goal is to stop abuse of login, eval tokens and paid model calls.
"""

from __future__ import annotations

from fastapi import Request
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.commerce.errors import CommerceError
from app.config import get_settings
from app.models import RateLimitCounter
from app.timeutil import utcnow


def client_key(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def check_rate_limit(session: Session, bucket: str, identity: str, limit_per_minute: int) -> None:
    settings = get_settings()
    if not settings.rate_limit_enabled or limit_per_minute <= 0:
        return
    now = utcnow()
    window = now.replace(second=0, microsecond=0)
    key = f"{bucket}:{identity}"[:120]
    row = session.scalar(
        select(RateLimitCounter).where(RateLimitCounter.key == key, RateLimitCounter.window_start == window)
    )
    if row is None:
        session.add(RateLimitCounter(key=key, window_start=window, count=1))
        # Opportunistic cleanup of old windows for this key.
        session.execute(delete(RateLimitCounter).where(RateLimitCounter.key == key, RateLimitCounter.window_start < window))
        session.flush()
        return
    row.count += 1
    session.flush()
    if row.count > limit_per_minute:
        raise CommerceError(
            "RATE_LIMITED", "Too many requests. Please wait a minute and try again.", http_status=429
        )
