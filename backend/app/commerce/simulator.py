"""Order lifecycle without a background worker.

At placement we compute and persist the time each stage starts. The current status is simply the
latest stage whose start time has passed. Serverless-friendly (nothing runs between requests),
deterministic, and easy to test by passing a different `now`.

    PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED      (or CANCELLED)

Delivery happens exactly at the promised ETA (max prep + travel). SIM_TIME_SCALE < 1 speeds
everything up for demos.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from math import ceil

from app.config import get_settings
from app.models import Order

STAGES = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")


def schedule(placed_at: datetime, max_prep_minutes: int, travel_minutes: int) -> dict[str, datetime]:
    s = get_settings()
    scale = s.sim_time_scale

    def at(minutes: float) -> datetime:
        return placed_at + timedelta(minutes=minutes * scale)

    preparing = s.sim_preparing_minutes
    out_for_delivery = max(float(max_prep_minutes), preparing + 1.0)
    return {
        "PLACED": placed_at,
        "ACCEPTED": at(min(s.sim_accept_minutes, preparing)),
        "PREPARING": at(preparing),
        "OUT_FOR_DELIVERY": at(out_for_delivery),
        "DELIVERED": at(out_for_delivery + travel_minutes),
    }


def stage_times(order: Order) -> dict[str, datetime]:
    return {
        "PLACED": order.placed_at,
        "ACCEPTED": order.accepted_at,
        "PREPARING": order.preparing_at,
        "OUT_FOR_DELIVERY": order.out_for_delivery_at,
        "DELIVERED": order.delivered_at,
    }


def status_at(order: Order, now: datetime) -> str:
    if order.cancelled_at is not None and order.cancelled_at <= now:
        return "CANCELLED"
    current = "PLACED"
    for stage, start in stage_times(order).items():
        if start <= now:
            current = stage
    return current


def cancellable(order: Order, now: datetime) -> bool:
    """Cancellation is allowed only before the kitchen starts PREPARING."""
    return order.cancelled_at is None and now < order.preparing_at


def minutes_remaining(order: Order, now: datetime) -> int:
    """Counts down from the promised ETA, also when SIM_TIME_SCALE makes the simulator faster than a real clock."""
    if order.cancelled_at is not None:
        return 0
    left = (order.delivered_at - now) / (order.delivered_at - order.placed_at)
    return max(0, ceil(left * order.eta_minutes))
