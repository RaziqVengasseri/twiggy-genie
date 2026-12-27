"""Replay the design scenarios offline in a separate process with an in-memory catalogue.

Run from backend with python -m evals.check_ai_design. A nonzero exit indicates
unmet expectations. This does not write the official evaluation results.
"""

import asyncio
import json
import os
from pathlib import Path

from evals.run_evals import EvalClient

SCENARIOS = Path(__file__).resolve().parents[2] / "docs" / "ai-scenarios.json"
READ_TOOLS = {"search_restaurants", "get_menu", "view_cart", "track_order"}


async def check_case(client: EvalClient, profile: dict, case: dict) -> list[str]:
    token = await client.token(profile | case.get("profile_patch", {}))
    conversation = None
    previous, rules_before = [], (await client.get(token, "/api/cart"))["order_rules"]
    failures = []
    for index, step in enumerate(case["steps"], 1):
        turn = await client.chat(token, step["say"], conversation)
        conversation = turn["conversation_id"]
        cart = await client.get(token, "/api/cart")
        orders = (await client.get(token, "/api/orders"))["orders"]
        items = sorted((line["dish_id"], line["quantity"]) for line in cart["items"])
        tools = [entry["tool"] for entry in turn["trace"]]
        # "No peanuts" is kept with the cart since 27 December, and that is a call of edit_cart too. It changes no dish.
        allowed = READ_TOOLS | ({"edit_cart"} if cart["order_rules"] != rules_before else set())
        observed = {
            "items": sum(qty for _, qty in items),
            "orders": len(orders),
            "order_total": orders[0]["total"] if orders else None,
            "pending": turn["pending"],
            "restaurant": cart.get("restaurant_id"),
            "read_only": items == previous and set(tools) <= allowed,
            "question": turn["reply"].count("?") == 1,
            "model_calls": turn["usage"]["llm_calls"],
        }
        expected = {"orders": 0, "model_calls": 0, **step}
        differences = [
            f"{key} expected {value!r}, got {observed[key]!r}"
            for key, value in expected.items()
            if key != "say" and observed[key] != value
        ]
        if differences:
            failures.append(f"  turn {index}  {', '.join(differences)}  cart={items}  tools={tools}")
        previous, rules_before = items, cart["order_rules"]
    return failures


async def main() -> int:
    # Set the isolated environment before importing the application or its settings.
    os.environ.update(
        DATABASE_URL="sqlite://", RATE_LIMIT_ENABLED="false", GROQ_API_KEY="", LLM_API_KEY="",
        MCP_CLIENT_MODE="asgi", FRONTEND_DIST_DIR="", HIGH_VALUE_THRESHOLD="2000",
    )
    from app.config import get_settings
    from app.db import configure_engine, session_scope
    from app.main import app
    from app.models import Base
    from app.seed import seed_catalogue

    settings = get_settings()
    if settings.llm_enabled or settings.mcp_client_mode != "asgi" or settings.database_url != "sqlite://":
        raise RuntimeError("The design checks require an isolated offline process.")
    fixture = json.loads(SCENARIOS.read_text(encoding="utf-8"))
    engine = configure_engine("sqlite://")
    Base.metadata.create_all(engine)
    with session_scope() as db:
        seed_catalogue(db)
    client = EvalClient(None, app)
    failed = 0
    try:
        async with app.router.lifespan_context(app):
            for case in fixture["cases"]:
                failures = await check_case(client, fixture["profile"], case)
                print("FAIL" if failures else "PASS", case["id"], case["goal"])
                if failures:
                    failed += 1
                    print(*failures, sep="\n")
    finally:
        await client.http.aclose()
        engine.dispose()
    total = len(fixture["cases"])
    print(f"Offline design checks  {total - failed}/{total} passed, {failed} failed")
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
