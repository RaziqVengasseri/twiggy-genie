"""Distance and ETA.

ETA = the longest preparation time among the items (kitchens cook them in parallel)
      + one distance-based trip from the restaurant to the customer.
Travel uses straight-line (haversine) distance at a configurable average speed. It is a documented
approximation; a routing API would be more realistic but costs money and adds a network dependency.
"""

from __future__ import annotations

import math

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Restaurant

_EARTH_RADIUS_KM = 6371.0
_city_centre_cache: dict[str, tuple[float, float]] = {}


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * _EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def travel_minutes(distance_km: float, speed_kmph: float | None = None) -> int:
    speed = speed_kmph or get_settings().average_speed_kmph
    return max(1, math.ceil(distance_km / speed * 60))


def eta_minutes(max_prep_minutes: int, distance_km: float) -> int:
    return max_prep_minutes + travel_minutes(distance_km)


def city_centre(session: Session, city: str) -> tuple[float, float] | None:
    """Reference point for profiles without coordinates (e.g. evaluation users): the mean position
    of that city's restaurants. Deterministic and derived from the supplied data."""
    if city in _city_centre_cache:
        return _city_centre_cache[city]
    row = session.execute(
        select(func.avg(Restaurant.lat), func.avg(Restaurant.lng)).where(Restaurant.city == city)
    ).one()
    if row[0] is None:
        return None
    centre = (round(float(row[0]), 5), round(float(row[1]), 5))
    _city_centre_cache[city] = centre
    return centre


def known_cities(session: Session) -> list[str]:
    return sorted(session.scalars(select(Restaurant.city).distinct()).all())


def canonical_city(session: Session, value: str) -> str | None:
    """Case-insensitive city match against the catalogue ('bengaluru' -> 'Bengaluru')."""
    lookup = {c.lower(): c for c in known_cities(session)}
    aliases = {"bangalore": "bengaluru", "bombay": "mumbai", "new delhi": "delhi", "madras": "chennai"}
    key = value.strip().lower()
    return lookup.get(aliases.get(key, key))
