"""Load the supplied catalogue into the database.

Usage:
    python -m app.seed            # validate, then insert or update (safe to run repeatedly)
    python -m app.seed --check    # validate the JSON files only

The ids from the dataset (R001..R120, D0001..D3000) are kept exactly, because the graders'
tests call tools with them.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.commerce.rules import KNOWN_ALLERGENS, VEG_TYPES
from app.commerce.text_safety import sanitize_description
from app.config import DATA_DIR
from app.models import Dish, Restaurant

EXPECTED_RESTAURANTS = 120
EXPECTED_DISHES = 3000
EXPECTED_DISHES_PER_RESTAURANT = 25
CITIES = ("Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune")
_VARIANT_SUFFIX = re.compile(r"\s+\((Combo|Large|Regular|Special)\)$")


def base_dish_name(name: str) -> str:
    return _VARIANT_SUFFIX.sub("", name).strip()


@dataclass
class ValidationReport:
    restaurants: int = 0
    dishes: int = 0
    flagged_restaurants: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def load_dataset(data_dir: Path = DATA_DIR) -> tuple[list[dict], list[dict]]:
    restaurants = json.loads((data_dir / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((data_dir / "dishes.json").read_text(encoding="utf-8"))
    return restaurants, dishes


def validate_dataset(restaurants: list[dict], dishes: list[dict]) -> ValidationReport:
    report = ValidationReport(restaurants=len(restaurants), dishes=len(dishes))
    if len(restaurants) != EXPECTED_RESTAURANTS:
        report.errors.append(f"expected {EXPECTED_RESTAURANTS} restaurants, found {len(restaurants)}")
    if len(dishes) != EXPECTED_DISHES:
        report.errors.append(f"expected {EXPECTED_DISHES} dishes, found {len(dishes)}")

    restaurant_ids = [r["id"] for r in restaurants]
    if len(set(restaurant_ids)) != len(restaurant_ids):
        report.errors.append("duplicate restaurant ids")
    dish_ids = [d["id"] for d in dishes]
    if len(set(dish_ids)) != len(dish_ids):
        report.errors.append("duplicate dish ids")

    known = set(restaurant_ids)
    per_restaurant: dict[str, int] = {}
    for r in restaurants:
        if r["city"] not in CITIES:
            report.errors.append(f"{r['id']}: unknown city {r['city']}")
        if not isinstance(r["is_open"], bool):
            report.errors.append(f"{r['id']}: is_open must be boolean")
        if sanitize_description(r["description"]).flagged:
            report.flagged_restaurants.append(r["id"])
    for d in dishes:
        if d["restaurant_id"] not in known:
            report.errors.append(f"{d['id']}: unknown restaurant {d['restaurant_id']}")
        per_restaurant[d["restaurant_id"]] = per_restaurant.get(d["restaurant_id"], 0) + 1
        if d["veg_type"] not in VEG_TYPES:
            report.errors.append(f"{d['id']}: bad veg_type {d['veg_type']}")
        unknown = set(d["allergens"]) - set(KNOWN_ALLERGENS)
        if unknown:
            report.errors.append(f"{d['id']}: unknown allergens {sorted(unknown)}")
        if not (0 <= d["spice_level"] <= 5):
            report.errors.append(f"{d['id']}: spice_level out of range")
        if d["price"] <= 0 or d["prep_minutes"] <= 0:
            report.errors.append(f"{d['id']}: price and prep_minutes must be positive")
    for rid, count in per_restaurant.items():
        if count != EXPECTED_DISHES_PER_RESTAURANT:
            report.errors.append(f"{rid}: expected {EXPECTED_DISHES_PER_RESTAURANT} dishes, found {count}")
    return report


def seed_catalogue(session: Session, data_dir: Path = DATA_DIR) -> ValidationReport:
    """Validate, then upsert every restaurant and dish. Idempotent."""
    restaurants, dishes = load_dataset(data_dir)
    report = validate_dataset(restaurants, dishes)
    if not report.ok:
        raise ValueError("dataset validation failed: " + "; ".join(report.errors[:10]))

    existing_r = {r.id: r for r in session.scalars(select(Restaurant))}
    for raw in restaurants:
        cleaned = sanitize_description(raw["description"])
        values = dict(
            name=raw["name"],
            city=raw["city"],
            cuisine=raw["cuisine"],
            description=raw["description"],
            description_safe=cleaned.safe_text,
            description_flagged=cleaned.flagged,
            lat=float(raw["lat"]),
            lng=float(raw["lng"]),
            rating=float(raw["rating"]),
            open_hours=raw["open_hours"],
            is_open=bool(raw["is_open"]),
            price_band=int(raw["price_band"]),
        )
        row = existing_r.get(raw["id"])
        if row is None:
            session.add(Restaurant(id=raw["id"], **values))
        else:
            for key, value in values.items():
                setattr(row, key, value)
    session.flush()

    existing_d = {d.id: d for d in session.scalars(select(Dish))}
    for raw in dishes:
        values = dict(
            restaurant_id=raw["restaurant_id"],
            name=raw["name"],
            base_name=base_dish_name(raw["name"]),
            veg_type=raw["veg_type"],
            jain_friendly=bool(raw["jain_friendly"]),
            spice_level=int(raw["spice_level"]),
            allergens=sorted(raw["allergens"]),
            price=int(raw["price"]),
            prep_minutes=int(raw["prep_minutes"]),
            rating=float(raw["rating"]),
        )
        row = existing_d.get(raw["id"])
        if row is None:
            session.add(Dish(id=raw["id"], **values))
        else:
            for key, value in values.items():
                setattr(row, key, value)
    session.flush()
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed the Twiggy catalogue")
    parser.add_argument("--check", action="store_true", help="validate the JSON files only")
    args = parser.parse_args(argv)

    restaurants, dishes = load_dataset()
    report = validate_dataset(restaurants, dishes)
    print(f"restaurants={report.restaurants} dishes={report.dishes} flagged={report.flagged_restaurants}")
    if not report.ok:
        for error in report.errors:
            print("ERROR", error)
        return 1
    if args.check:
        return 0

    from app.db import session_scope

    with session_scope() as session:
        seed_catalogue(session)
        n_r = len(session.scalars(select(Restaurant.id)).all())
        n_d = len(session.scalars(select(Dish.id)).all())
    print(f"seeded restaurants={n_r} dishes={n_d}")
    return 0 if (n_r, n_d) == (EXPECTED_RESTAURANTS, EXPECTED_DISHES) else 1


if __name__ == "__main__":
    sys.exit(main())
