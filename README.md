# Twiggy Genie

Order food from any AI assistant, safely. Twiggy Genie is a food-delivery commerce backend, an authenticated
**MCP server** that exposes it as tools, and **Genie**, Twiggy's own chat assistant that orders through those
same tools. Diet, allergens, budgets and confirmations are enforced in code on the server, so Claude
Desktop, Cursor and the graders' scripts all meet the same rules as Genie.

- Live link: _not deployed yet (see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md))_
- [Architecture](ARCHITECTURE.md) · [AI design and acceptance checks](docs/AI_DESIGN.md) · [Technology choices and alternatives](docs/TECH_STACK.md) · [API and MCP reference](docs/API.md) ·
  AI usage: [AI_USAGE.md](AI_USAGE.md) · Learning notes: [LEARNING_NOTES.md](LEARNING_NOTES.md)

## Feature status

| Requirement | Status | Where |
|---|---|---|
| M1 Auth and profile | ✅ register, login, logout, profile (address, diet incl. eggetarian, allergens, default budget), per-user isolation | `backend/app/auth`, `api/routes_auth.py` |
| M2 Commerce API | ✅ search filters (cuisine, veg, price, rating, ETA, spice), ETA = max prep + distance travel, menus, carts, lifecycle simulator, closed restaurants blocked | `backend/app/commerce` |
| M3 MCP server | ✅ `/mcp` stateless Streamable HTTP, bearer per user, 8 required tools + `edit_cart`, typed input and output schemas, structured errors; tested with the official MCP client over HTTP | `backend/app/mcp_server` |
| M4 Genie agent | In review. Multi-turn edits and previews work in the sample suite. Additional cases expose false consent, unintended edits and substitutions. | [AI design checks](docs/AI_DESIGN.md) |
| M5 Guardrails in code | In review. Profile checks, staged approvals and description filtering are implemented. Restrictions given in chat can be lost during named-restaurant selection and swaps. | [AI design checks](docs/AI_DESIGN.md) |
| M6 Evals | ✅ all 40 intents end to end; success, violations, tool calls, latency, cost | `backend/evals/run_evals.py` |
| G1 Streaming + tool trace | ✅ SSE with live tool calls, results and cart updates | `api/routes_chat.py`, `frontend` |
| G2 Preference memory | ⏸ deferred by decision | |
| G3 Pushed live tracking | ⏸ deferred by decision; tracking works on request (`track_order`, chat), and the orders page refreshes every 10 s | |
| Bonus: voice | ✅ push-to-talk → Groq Whisper → editable transcript → same workflow; spoken replies via SpeechSynthesis (needs `GROQ_API_KEY`) | `api/routes_voice.py`, `hooks/useVoice.ts` |
| Bonus: Hinglish, group orders, weather | ❌ not built | |

## Quick start (local)

Requirements: Python 3.12+ (developed on 3.13), Node 20+ (developed on 24), and optionally PostgreSQL.

```bash
# backend
cd backend
python -m venv .venv
.venv/Scripts/pip install -r requirements-dev.txt      # .venv/bin/pip on macOS/Linux
cp ../.env.example .env                                # then edit; SQLite works out of the box
alembic upgrade head                                   # create tables
python -m app.seed                                     # load + validate 120 restaurants / 3,000 dishes
python -m app.seed_demo                                # demo logins (below)
uvicorn app.main:app --reload --port 8000

# frontend (second terminal)
cd frontend
npm install
npm run dev                                            # http://localhost:5173 (proxies /api and /mcp to :8000)
```

Single-process mode: `npm run build` in `frontend/`, then set `FRONTEND_DIST_DIR=../frontend/dist` and
open http://localhost:8000.

Without `GROQ_API_KEY`, Genie uses its built-in rule-based parser (no model calls) and voice input is disabled.
Everything else works the same.

### Test logins (after `python -m app.seed_demo`)

| Email | Password | Profile |
|---|---|---|
| demo@twiggy.test | twiggy-demo-1 | Bengaluru, veg, peanut allergy, budget ₹500 |
| jain@twiggy.test | twiggy-demo-2 | Mumbai, Jain, budget ₹400 |
| nonveg@twiggy.test | twiggy-demo-3 | Hyderabad, non-veg, shellfish allergy, budget ₹800 |

These are demo-only credentials for this app.

## Getting a test token for MCP

```bash
curl -X POST http://localhost:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# {"token":"twg_eval_..."}   -> use as: Authorization: Bearer twg_eval_...
```

Signed-in users can also create revocable personal tokens on the **Connect an assistant** page, which shows
ready-made config for:
- **MCP Inspector:** Streamable HTTP, URL `/mcp`, bearer token.
- **Cursor:** `url` plus a `headers.Authorization` entry.
- **Claude Desktop:** through `mcp-remote` with an `Authorization` header.

## Evaluation results

`python -m evals.run_evals` runs all 40 intents. Each gets a fresh user through `/api/eval/token`, then plays a
cooperative user (yes to previews and approvals, option 1 for choices) for up to 6 turns, and grades the API state
with rules. Catalogue gaps (a dish or cuisine the city does not have) are classified separately from agent failures.

Latest run (2026-12-22, **offline rule-based parser**, because no Groq key was available while building):

| Metric | Value |
|---|---|
| Intents run | 40 |
| Task success | 40/40 (100%) |
| Constraint violations | 0 |
| Average tool calls per intent | 3.85 |
| Average model calls per intent | 0.0 (offline mode) |
| Average end-to-end latency per intent | 99 ms (in-process) |
| Cost | $0 (offline mode) |
| Intents involving a catalogue gap | 8 (handled with explanations and alternatives) |

The first run scored **35/40**: "egg fried rice" for egg-allergic users was silently replaced by another fried rice.
The fix and analysis are in [backend/evals/results/HISTORY.md](backend/evals/results/HISTORY.md), and per-intent
detail in [backend/evals/results/latest.md](backend/evals/results/latest.md).
**Still to do:** record a live-model run with `GROQ_API_KEY` set to report real tokens, latency and cost.

### Additional AI design checks

The [12 targeted scenarios](docs/ai-scenarios.json) are separate from the supplied 40 cases. In the initial offline
review, four passed and eight exposed gaps. For example, a question about the preview triggered placement, and
a chat-only peanut exclusion was dropped on a swap. Run `python -m evals.check_ai_design` from `backend/`
to reproduce the checks in memory. The [AI design](docs/AI_DESIGN.md) describes the proposed fixes.

## Tests

```bash
cd backend
pytest                                    # 60 tests on in-memory SQLite (1 Postgres-only test skipped)
TEST_DATABASE_URL=postgresql+psycopg://postgres@localhost:5432/twiggy_test pytest   # all 60 on Postgres
```

| Suite | What it covers |
|---|---|
| `test_commerce.py` | Search, guardrails, cart rules, approvals, confirmation binding, simulator, cancellation, isolation |
| `test_mcp.py` | The official MCP client: exact tool names, schemas, 401, a full order, structured errors, injection, isolation |
| `test_agent.py` | Genie multi-turn flows, clarifying questions, refusals, approvals; LLM merge and failure fallback (mocked) |
| `test_api.py` | Auth, profile, eval contract, personal tokens, chat JSON and SSE, isolation |
| `test_voice.py` | Transcription with a mocked Whisper |
| `test_safety.py` | All 8 injected restaurants through Genie, concurrent placement (Postgres), idempotency, rate limits |

## Configuration

All settings are environment variables: see [.env.example](.env.example). Key ones: `DATABASE_URL`,
`GROQ_API_KEY`, `LLM_MODEL`, `CONFIRMATION_TTL_SECONDS` (300), `HIGH_VALUE_THRESHOLD` (2000), `AVERAGE_SPEED_KMPH`
(20), `SIM_TIME_SCALE`, `MCP_CLIENT_MODE`.

## Assumptions

- ETA uses straight-line (haversine) distance at 20 km/h, plus the longest prep time in the order. Evaluation users
  and new profiles without coordinates are placed at their city's centre (the mean of that city's restaurants).
- `is_open` alone decides availability; `open_hours` is displayed only.
- Prices include everything: no taxes or delivery fees.
- "Spicy" means spice level ≥ 3, "mild" means ≤ 1, and "less spicy" means lower than the current item.
- Allergens outside the dataset's seven are stored but flagged as unverifiable.

## Project layout

```
backend/   FastAPI app (app/), Alembic migrations, tests, eval runner, dataset copy (data/)
frontend/  React + Vite + Tailwind web app
api/       Vercel entry point (imports backend/app/main.py)
docs/      API and deployment guides
```
