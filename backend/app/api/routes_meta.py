"""Health check and public reference data for the sign-up form and the Connect page."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.commerce.geo import city_centre, known_cities
from app.commerce.rules import DIETS, KNOWN_ALLERGENS
from app.config import get_settings
from app.db import get_db
from app.models import Dish, Restaurant

router = APIRouter()


@router.get("/api/health")
def health(db: Session = Depends(get_db)) -> dict:
    restaurants = db.scalar(select(func.count()).select_from(Restaurant)) or 0
    dishes = db.scalar(select(func.count()).select_from(Dish)) or 0
    settings = get_settings()
    return {
        "status": "ok",
        "restaurants": restaurants,
        "dishes": dishes,
        "llm_configured": settings.llm_enabled,
        "llm_model": settings.llm_model,
    }


@router.get("/api/meta")
def meta(db: Session = Depends(get_db)) -> dict:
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
