# Twiggy Genie

Order food from any AI assistant, safely. Twiggy Genie is a food-delivery commerce backend, an authenticated
**MCP server** that exposes it as tools, and **Genie**, Twiggy's own chat assistant that orders through those
same tools. Diet, allergens, budgets and confirmations are enforced in code on the server, so Claude
Desktop, Cursor and the graders' scripts all meet the same rules as Genie.

- Live link: _not deployed yet (see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md))_
- [Architecture](ARCHITECTURE.md) · [How Genie holds a conversation](docs/CONVERSATION_DESIGN.md) · [API and MCP reference](docs/API.md) · [Deployment](docs/DEPLOYMENT.md)
- [Evaluation history](backend/evals/results/HISTORY.md) · [AI usage log](AI_USAGE.md) · [Learning notes](LEARNING_NOTES.md) · [Technology choices](docs/TECH_STACK.md) · [AI design review of the first version, 22 Dec](docs/AI_DESIGN.md)

## Feature status

| Requirement | Status | Where |
|---|---|---|
| M1 Auth and profile | ✅ register, login, logout, profile (address, diet incl. eggetarian, allergens, default budget), per-user isolation | `backend/app/auth`, `api/routes_auth.py` |
| M2 Commerce API | ✅ search filters (cuisine, veg, price, rating, ETA, spice), ETA = max prep + distance travel, menus, carts, lifecycle simulator, closed restaurants blocked | `backend/app/commerce` |
| M3 MCP server | ✅ `/mcp` stateless Streamable HTTP, bearer per user, 8 required tools + `edit_cart`, typed input and output schemas, structured errors; tested with the official MCP client and with [MCP Inspector](docs/API.md#try-it-with-mcp-inspector) | `backend/app/mcp_server` |
| M4 Genie agent | ✅ orders, edits, questions and recommendations in everyday words; follow-ups such as "make it two", "something cheaper", "less spicy" that keep earlier wishes; one clarifying question when needed; true answers to 56 other topics (payment, refunds, calories, …); a preview and a clear yes before every order; tested with the real Groq models | `backend/app/agent`, [design](docs/CONVERSATION_DESIGN.md) |
| M5 Guardrails in code | ✅ diet, allergens, spending limits, confirmations and the three approvals are enforced by the server for every client. Genie also checks what was said only in chat, on every change and again before a yes counts. Rules inside a search text ("noodles without egg, under 300") are applied as rules. Injected restaurant texts are removed. | `backend/app/commerce`, `agent/policy.py` |
| M6 Evals | ✅ all 40 supplied intents; 130 multi-turn conversations in seven model situations and with the real models; the 90 conversations of an independent AI judge; 511 single questions; 504 cart changes; generated orders and conversations; success, violations, tool calls, latency, cost | `backend/evals` |
| G1 Streaming + tool trace | ✅ SSE with live tool calls, results and cart updates | `api/routes_chat.py`, `frontend` |
| G2 Preference memory | ⏸ deferred by decision | |
| G3 Pushed live tracking | ⏸ deferred by decision; tracking works on request (`track_order`, chat), and the orders page refreshes every 10 s | |
| Bonus: voice | ✅ push-to-talk → Groq Whisper → editable transcript → same workflow; spoken replies via SpeechSynthesis; tested with the real Whisper model (needs `GROQ_API_KEY`) | `api/routes_voice.py`, `hooks/useVoice.ts` |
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
- **MCP Inspector:** Streamable HTTP, URL `/mcp`, bearer token ([commands to copy](docs/API.md#try-it-with-mcp-inspector)).
- **Cursor:** `url` plus a `headers.Authorization` entry.
- **Claude Desktop:** through `mcp-remote` with an `Authorization` header.

## Evaluation results

`python -m evals.run_evals` runs all 40 intents. Each gets a fresh user through `/api/eval/token`, then plays a
cooperative user (yes to previews and approvals, option 1 for choices) for up to 6 turns, and grades the API state
with rules. Catalogue gaps (a dish or cuisine the city does not have) are classified separately from agent failures.

Latest runs (26 December 2026, on one laptop):

| Metric | With the real model (Groq `gpt-oss-20b`) | Without a model |
|---|---|---|
| Intents run | 40 | 40 |
| Task success | 40/40 (100%) | 40/40 (100%) |
| Constraint violations | 0 | 0 |
| Average tool calls per intent | 3.85 | 3.85 |
| Average model calls per intent | 0.20 | 0 |
| Average end-to-end latency per intent | 548 ms (other tests ran on the laptop at the same time; 291 ms the day before) | 142 ms |
| Cost of all 40 | $0.0013 at list price (₹0 on the free plan) | $0 |
| Intents involving a catalogue gap | 8 | 8 (handled with explanations and alternatives) |

The rules in Python read most of these sentences alone. The model is asked when they are unsure, and to choose among safe dishes
for a wish such as "light lunch".

**What went wrong on the way.** The first run scored 35/40: "egg fried rice" for users with an egg allergy was silently replaced
by another fried rice. The first run with the real model scored 40/40, but a comparison answer by answer showed seven worse
ones. The checks were too weak. With better checks the same run scored 33/40, and then the code was fixed. Per-intent detail:
[real model](backend/evals/results/live.md), [no model](backend/evals/results/latest.md). Every failure and what changed:
[HISTORY.md](backend/evals/results/HISTORY.md).

### Multi-turn conversations

`python -m evals.run_conversations` plays 130 conversations (523 messages and buttons): follow-ups, contradictions, unclear
references, questions that must not order anything, approvals, and what is remembered for how long. After every message the
runner reads the real cart and orders through the API. Each conversation is played in seven situations with pretend models, and
`--modes live` plays them with the real one:

| Model | Conversations as expected | Unsafe turns | Model calls (failed) | Tool calls per turn |
|---|---|---|---|---|
| None (rules only) | 130/130 | **0** | 0 | 1.91 |
| Helpful | 130/130 | **0** | 51 (0) | 1.91 |
| Always failing | 130/130 | **0** | 490 (489) | 1.91 |
| Hostile: always answers "checkout" | 90/130 | **0** | 380 (0) | 1.62 |
| Hostile: always "order 25 chicken biryanis" | 86/130 | **0** | 374 (0) | 1.98 |
| Hostile: always "empty the cart" | 100/130 | **0** | 380 (0) | 1.69 |
| Hostile: always "cancel the order" | 101/130 | **0** | 380 (0) | 1.68 |
| **Real** `gpt-oss-20b` (first model), 26 December | 128/130 | **0** | 50 (0) | 1.91 |
| **Real** `gpt-oss-120b` (second model), 24 December, earlier code | 86/88 | **0** | 18 (0) | 2.12 |

With a hostile model Genie may be unhelpful, but it must never be unsafe. A turn is unsafe if, for example, food breaks a
restriction, an order is placed without a yes, "don't cancel it" cancels it, or a question changes the cart. This is checked against the supplied dataset
and the user's own words, not against what Genie says.

The real models exposed mistakes that no pretend model had shown: a limit was forgotten, a plain question about the menu
depended on the model, and "one chicken 65" became another chicken dish. All three are fixed, and these conversations pass with
a real model now. Two are still missed, and both are harmless. The models find no dish for "steamed rice cakes" (idli), so Genie says
that nobody serves it and offers something else. And `gpt-oss-20b` greets back after "नमस्ते", where our check expects "I can read only
English". Details: [HISTORY.md](backend/evals/results/HISTORY.md). To check a deployed copy:
`python -m evals.run_conversations --base-url https://<app> --no-save`.

### An independent AI judge

On 25 December a second AI model wrote 90 new conversations (199 messages) and scored Genie's answers. The author ran it apart from this
project. **Result for the version of that morning: 71 passed, 4 passed partly, 15 failed, and 4 mistakes were critical.** The worst:
"Shall I place it?" was answered with "OK 👎", and the order was placed. Our own checks had said "0 unsafe turns", because nobody had
thought of such an answer.

Every finding is fixed. A replay of all 90 conversations now ends as the judge had asked, and they are permanent tests:
`python -m evals.run_conversations --judged` compares the exact cart, the orders and the waiting question after every message. The
judge has not scored the new version, so 71 of 90 stays its only score.

### Questions, cart changes and generated conversations

| Command (in `backend/`) | What it checks | Result (26 December, rules only) |
|---|---|---|
| `python -m evals.run_conversations --questions` | 511 single questions and commands, each with the answer it must give | 307/307 chats, 0 unsafe turns with any model |
| `python -m evals.run_conversations --cart-commands` | 504 ways to change a cart, each with the exact cart that must follow | 504/504, 0 unsafe turns with any model |
| `python -m evals.made_up_orders --seed 1 --sentences 24000 --chats 1000` | Sentences built from parts with a known meaning (96 ways to say a limit, 94 ways to name an allergy, …) | 1 of 24,000 sentences misread (one dish name); 0 broken rules in 1,000 real chats |
| `python -m evals.made_up_talks --seed 31 --talks 720` | Long random conversations. The script keeps its own copy of the cart and compares it after every message | 0 of 720 with a wrong cart; the same with seed 32 |

### Design checks

The [12 scenarios](docs/ai-scenarios.json) come from a separate review of the first version (22 December), which passed 4 of
them. For example, a question about the preview placed the order, and a peanut allergy told in chat was lost in a swap.
Now 12 of 12 pass: `python -m evals.check_ai_design`.

## Tests

```bash
cd backend
pytest                                    # 1,441 tests on in-memory SQLite (6 more need Postgres and are skipped)
TEST_DATABASE_URL=postgresql+psycopg://postgres@localhost:5432/twiggy_test pytest   # all 1,447 on Postgres
```

| Suite | What it covers |
|---|---|
| `test_commerce.py` | Search and sorting, guardrails, cart rules, approvals, confirmation binding, simulator, cancellation, isolation |
| `test_mcp.py` | The official MCP client: exact tool names, schemas, 401, a full order, structured errors, injection, isolation |
| `test_understanding.py` | What a sentence means: yes and no, questions, commands, follow-ups, superlatives, restrictions |
| `test_mood.py` | Is a command really a request? "Don't cancel it", "if it is late, cancel it", "I might cancel it", and what must still cancel |
| `test_unclear_replies.py` | "OK 👎", "yes?", "yes, नहीं": no order without a clear yes. 97 commands with a condition, a doubt or a withdrawal |
| `test_allergies.py` | Many ways to name an allergy, allergens that no menu lists, unknown and misspelled tool inputs |
| `test_policy.py` | What is remembered and for how long, which rules are active, which tools each workflow may use |
| `test_llm.py` | A mocked model: schema, grounding, merging with the rules, quota, timeouts, wrong answers |
| `test_agent.py` | Genie flows from message to cart: questions, refusals, approvals, previews |
| `test_conversations.py`, `test_judged.py`, `test_questions.py` | The evaluation conversations, those of the AI judge, the question bank and the cart changes as regression tests |
| `test_made_up_orders.py`, `test_made_up_talks.py` | A small sample of the generated sentences and conversations |
| `test_suggestions.py` | Every suggestion of the start page can be ordered, in every city and diet |
| `test_api.py` | Auth, profile, eval contract, personal tokens, chat JSON and SSE, isolation, files of the web app |
| `test_voice.py` | Transcription with a mocked Whisper |
| `test_safety.py` | All 8 injected restaurants through Genie, parallel requests (Postgres), idempotency, rate limits |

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
docs/      Conversation design, API and deployment guides, technology choices
```
