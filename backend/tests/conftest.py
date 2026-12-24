"""Shared test fixtures.

By default tests run on in-memory SQLite (fast, no setup). To run the same suite on real Postgres:
    TEST_DATABASE_URL=postgresql+psycopg://postgres@localhost:54329/twiggy_test pytest
"""

from __future__ import annotations

import os

os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "sqlite://")
os.environ["RATE_LIMIT_ENABLED"] = "false"
os.environ["GROQ_API_KEY"] = ""  # never call a real model from tests
os.environ["LLM_API_KEY"] = ""
os.environ["MCP_CLIENT_MODE"] = "asgi"
# Pin settings a developer's backend/.env might override (env vars win over .env in pydantic-settings).
os.environ["SIM_TIME_SCALE"] = "1.0"
os.environ["FRONTEND_DIST_DIR"] = ""
os.environ["HIGH_VALUE_THRESHOLD"] = "2000"
os.environ["CONFIRMATION_TTL_SECONDS"] = "300"

import pytest
from sqlalchemy import select

from app.config import get_settings

get_settings.cache_clear()

from app.auth.service import ProfileData, register_user  # noqa: E402
from app.db import configure_engine, session_factory, session_scope  # noqa: E402
from app.models import Base, Dish, Restaurant  # noqa: E402
from app.seed import seed_catalogue  # noqa: E402

CATALOGUE_TABLES = {"restaurants", "dishes"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(scope="session")
def engine():
    eng = configure_engine(os.environ["DATABASE_URL"])
    Base.metadata.drop_all(eng)
    Base.metadata.create_all(eng)
    with session_scope() as session:
        seed_catalogue(session)
    yield eng


@pytest.fixture(autouse=True)
def _clean_tables(engine):
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            if table.name not in CATALOGUE_TABLES:
                conn.execute(table.delete())


@pytest.fixture
def db(engine):
    session = session_factory()()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


def make_user(db, *, city="Bengaluru", diet="veg", allergens=(), budget=500, email=None) -> str:
    import uuid

    user = register_user(
        db,
        email=email or f"u{uuid.uuid4().hex[:8]}@example.com",
        password="password123",
        display_name="Test",
        profile=ProfileData(city=city, diet=diet, allergens=list(allergens), default_budget=budget),
    )
    db.commit()
    return user.id


def find_dish(db, *, city: str, base_name: str, open_only: bool = True) -> Dish:
    stmt = (
        select(Dish)
        .join(Restaurant, Restaurant.id == Dish.restaurant_id)
        .where(Restaurant.city == city, Dish.base_name == base_name)
        .order_by(Dish.price, Dish.id)
    )
    if open_only:
        stmt = stmt.where(Restaurant.is_open.is_(True))
    dish = db.scalars(stmt).first()
    assert dish is not None, f"no {base_name} in {city}"
    return dish
