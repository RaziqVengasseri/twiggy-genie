"""Health check and public reference data for the sign-up form and the Connect page."""

from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import Connection, func, inspect, select

from app.commerce.geo import city_centre, known_cities
from app.commerce.rules import DIETS, KNOWN_ALLERGENS
from app.config import get_settings
from app.db import session_scope
from app.models import Base, Dish, Restaurant

router = APIRouter()


@router.get("/api/health")
def health() -> dict:
    """Is the app running? It does not touch the database, so a monitor cannot keep the free database awake."""
    settings = get_settings()
    return {"status": "ok", "llm_configured": settings.llm_enabled, "llm_model": settings.llm_model}


@router.get("/api/health/database")
def database_health() -> dict:
    """Are the tables those of this version, and is the catalogue loaded? For a check after deploying, not for a monitor."""
    with session_scope() as db:
        if missing := missing_columns(db.connection()):
            return {"status": "migration needed", "run": "alembic upgrade head", "missing": missing}
        restaurants = db.scalar(select(func.count()).select_from(Restaurant)) or 0
        dishes = db.scalar(select(func.count()).select_from(Dish)) or 0
        return {"status": "ok" if restaurants and dishes else "empty", "restaurants": restaurants, "dishes": dishes}


def missing_columns(database: Connection) -> list[str]:
    """What the code needs and the database does not have: the sign of a migration that was not run."""
    there = {(table, column["name"]) for (_, table), columns in inspect(database).get_multi_columns().items() for column in columns}
    return [f"{table.name}.{column.name}" for table in Base.metadata.sorted_tables for column in table.columns if (table.name, column.name) not in there]


@router.get("/api/meta")
def meta() -> dict:
    with session_scope() as db:
        settings = get_settings()
        cities = []
        for city in known_cities(db):
            centre = city_centre(db, city)
            cities.append({"name": city, "lat": centre[0] if centre else None, "lng": centre[1] if centre else None})
        return {
            "cities": cities,
            "diets": list(DIETS),
            "allergens": list(KNOWN_ALLERGENS),
            "mcp_url": settings.public_base_url.rstrip("/") + "/mcp",
            "high_value_threshold": settings.high_value_threshold,
            "voice_enabled": settings.llm_enabled,
        }
