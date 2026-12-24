# Twiggy Genie: implementation progress

This file is the recovery point. Read it first if a session is interrupted.

Last updated: 2026-12-22. **All 10 phases are implemented and tested locally.** Remaining work needs the author:
a Groq key, deployment, a git repository and review.

## Confirmed decisions (2026-12-22)

- React + TypeScript + Vite 8 + Tailwind 4 frontend; Python 3.13 FastAPI backend; SQLAlchemy 2.1, Alembic, Pydantic 2.
- PostgreSQL (Neon in production). Tests run on SQLite by default and on real Postgres with `TEST_DATABASE_URL`.
- The official MCP Python SDK **2.4.0** (`MCPServer`, formerly `FastMCP`), stateless Streamable HTTP at `/mcp`.
- A hybrid agent (the LLM extracts intent, Python decides): Groq `openai/gpt-oss-20b`, Groq Whisper, browser TTS.
- SSE streaming, Pytest, a Vercel + Neon target, ₹0 budget.

## Phase status

| Phase | Status | Evidence |
|---|---|---|
| 1 Foundation | Done | config, logging, `.env.example`, `.gitignore`, venv |
| 2 Database | Done | Alembic 0001; seed validates 120/3,000 (8 injected descriptions flagged); idempotent |
| 3 Authentication | Done | `test_api.py` (register, login, logout, profile, tokens, eval contract, isolation) |
| 4 Commerce engine | Done | `test_commerce.py` (19 tests) |
| 5 MCP server | Done | `test_mcp.py` (7 tests, official client) plus a live uvicorn check over real HTTP |
| 6 Genie agent | Done | `test_agent.py` (11 tests incl. LLM merge and failure fallback with a mock) |
| 7 Frontend | Done | `npm run build` OK; manual browser run: login → order → confirm → track |
| 8 Voice | Done (mocked) | `test_voice.py` (4 tests); live Whisper needs `GROQ_API_KEY` |
| 9 Tests and evals | Done | 60 tests pass on Postgres (59 + 1 skipped on SQLite); eval 40/40, 0 violations (offline parser), 3 recorded runs |
| 10 Documentation | Done | README, ARCHITECTURE (Mermaid), docs/API.md, docs/DEPLOYMENT.md, AI_USAGE.md, LEARNING_NOTES.md |

## Test results (2026-12-22)

- `pytest` (SQLite): **59 passed, 1 skipped** (the Postgres-only concurrency test).
- `TEST_DATABASE_URL=...54329/twiggy_test pytest`: **60 passed**.
- `python -m evals.run_evals --offline`: **40/40, 0 constraint violations**, 3.85 tool calls and about 100 ms per intent.
  Run 1 was 35/40; see `backend/evals/results/HISTORY.md`.

## Needs live verification (no credentials here)

- Groq LLM intent extraction and Whisper transcription with a real `GROQ_API_KEY`. Code paths are tested with
  `httpx.MockTransport`.
- A live-model eval run (`python -m evals.run_evals` with the key set) for real token, latency and cost numbers.
- Vercel deployment: lifespan support, SSE streaming and rewrites (see docs/DEPLOYMENT.md, items marked ⚠).
- Claude Desktop and Cursor connection with a personal token. The official MCP client over HTTP works; MCP Inspector
  was not opened.

## Known issues and assumptions

- ETA uses haversine distance at 20 km/h; profile locations default to the city centre (no geocoding).
- `is_open` alone decides availability; `open_hours` is informational.
- DNS-rebinding host checks are off unless `MCP_ALLOWED_HOSTS` is set; bearer tokens protect every call.
- G2 preference memory, G3 pushed tracking, Hinglish, group orders and weather were deferred by decision.
- No git repository was configured, so **no commits were made**.

## Local environment on this machine

- Backend venv: `backend/.venv`. Frontend deps: `frontend/node_modules`. Build output: `frontend/dist`.
- A private Postgres 18 cluster at `twiggy-genie/.pgdata` on port 54329 (trust auth, git-ignored), with databases
  `twiggy` (seeded, demo users) and `twiggy_test`. Restart it with `pg_ctl -D .pgdata -o "-p 54329" start`.
- `backend/.env` (git-ignored) points at that database and serves the built UI from FastAPI on port 8000.
- A preview launch config is at `../.claude/launch.json` (Accio root, outside the project).

## Exact next steps for the author

1. Read `LEARNING_NOTES.md` (reading order in A2), then the code it points to.
2. `git init` in `twiggy-genie/`, commit, create the public GitHub repository and push. Commit daily so the
   history spans the days.
3. Add `GROQ_API_KEY` to `backend/.env`, run `python -m evals.run_evals --output live-1`, and update README numbers.
4. Deploy (docs/DEPLOYMENT.md), verify the ⚠ items, and put the live URL in the README.
5. Try MCP Inspector, Cursor or Claude Desktop with a personal token from the Connect page.
