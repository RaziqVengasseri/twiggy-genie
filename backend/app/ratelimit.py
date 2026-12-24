"""Fixed-window rate limiting stored in Postgres (no Redis or other extra service).

Good enough for a demo's traffic: one row per (bucket, client, minute). The window is coarse,
which is acceptable here; the goal is to stop abuse of login, eval tokens and paid model calls.
"""

from __future__ import annotations

from fastapi import Request
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.commerce.errors import CommerceError
from app.config import get_settings
from app.db import insert_or
from app.models import RateLimitCounter
from app.timeutil import utcnow


def client_key(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def check_rate_limit(session: Session, bucket: str, identity: str, limit_per_minute: int) -> None:
    """Count this request, and refuse it above the limit. Call it before anything else in the request.

    Counting is one statement, so requests that arrive together cannot collide. It is committed at once: a request that
    fails later (a wrong password) must still count, and the row must not stay locked while the request does its work.
    """
    if not get_settings().rate_limit_enabled or limit_per_minute <= 0:
        return
    window = utcnow().replace(second=0, microsecond=0)
    key = f"{bucket}:{identity}"[:120]
    count = session.scalar(
        insert_or(session, RateLimitCounter)
        .values(key=key, window_start=window, count=1)
        .on_conflict_do_update(index_elements=["key", "window_start"], set_={"count": RateLimitCounter.count + 1})
        .returning(RateLimitCounter.count)
    )
    if count == 1:  # a new minute: the older rows of this key are no longer needed
        session.execute(delete(RateLimitCounter).where(RateLimitCounter.key == key, RateLimitCounter.window_start < window))
    session.commit()
    if count > limit_per_minute:
        raise CommerceError("RATE_LIMITED", "Too many requests. Please wait a minute and try again.", http_status=429)
