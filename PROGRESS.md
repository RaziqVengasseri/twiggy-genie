# Twiggy Genie: implementation progress

This file is the recovery point. Read it first if a session is interrupted.

Last updated: 2026-12-24. **Everything is built and tested locally**, including the reworked Genie agent
(`docs/CONVERSATION_DESIGN.md`), the real Groq models and voice. What remains needs the author: the Neon sign-in, the push to
GitHub, the deployment, one real MCP client, study, and the submission (27 December, 11:59 PM IST).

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
| 4 Commerce engine | Done | `test_commerce.py` |
| 5 MCP server | Done | `test_mcp.py` (official client) plus a live uvicorn check over real HTTP |
| 6 Genie agent | Done, reworked 24 Dec | `test_understanding.py`, `test_policy.py`, `test_llm.py`, `test_agent.py`, `test_conversations.py` |
| 7 Frontend | Done | `npm run build` OK; manual browser run: login → order → confirm → track |
| 8 Voice | Done | `test_voice.py`; two spoken sentences with the real Whisper model gave the right limit and the right allergy |
| 9 Tests and evals | Done | see the test results below |
| 10 Documentation | Done | README, ARCHITECTURE (Mermaid), docs/API.md, docs/DEPLOYMENT.md, AI_USAGE.md, LEARNING_NOTES.md |

## Test results (2026-12-24)

- `pytest`: SQLite **569 passed, 6 skipped** (they need Postgres); Postgres **575 passed**.
- `python -m evals.run_evals --offline`: **40/40, 0 violations**, 3.83 tool calls, 156 ms per request.
- `python -m evals.run_evals --output live` (real `gpt-oss-20b`): **40/40, 0 violations**, 9 model calls, $0.0015.
- `python -m evals.run_conversations`: **88/88** in the three normal situations, **0 unsafe turns** in all six.
- `… --modes live` with the real models: `gpt-oss-120b` **86/88** (one of the two misses is fixed since), `gpt-oss-20b`
  75/78 with earlier code; **0 unsafe turns** in both. The misses are in `backend/evals/results/HISTORY.md`.
- `python -m evals.check_ai_design`: **12/12**. 40 chats at the same moment: all answered in 4.6 s.

## Needs live verification

- Vercel deployment: lifespan support, SSE streaming and rewrites (see docs/DEPLOYMENT.md, items marked ⚠).
- Claude Desktop, Cursor or MCP Inspector with a personal token. The official MCP client over HTTP works; none of the three
  apps was opened yet.
- `gpt-oss-20b` on all 88 conversations with the final code, and `run_evals --model-reads-all` for all 40 requests. Each needs a
  day with a fresh quota (100 calls).

## Known issues and assumptions

- ETA uses haversine distance at 20 km/h; profile locations default to the city centre (no geocoding).
- `is_open` alone decides availability; `open_hours` is informational.
- DNS-rebinding host checks are off unless `MCP_ALLOWED_HOSTS` is set; bearer tokens protect every call.
- G2 preference memory, G3 pushed tracking, Hinglish, group orders and weather were deferred by decision.
- Git: branch `main`, remote `origin` is set. **Nothing is pushed yet.**

## Local environment on this machine

- Backend venv: `backend/.venv`. Frontend deps: `frontend/node_modules`. Build output: `frontend/dist`.
- A private Postgres 18 cluster at `twiggy-genie/.pgdata` on port 54329 (trust auth, git-ignored), with databases
  `twiggy` (seeded, demo users) and `twiggy_test`. Restart it with `pg_ctl -D .pgdata -o "-p 54329" start`.
- `backend/.env` (git-ignored) points at that database and serves the built UI from FastAPI on port 8000.
- A preview launch config is at `../.claude/launch.json` (Accio root, outside the project).

## Exact next steps for the author

1. Connect Neon, then create the tables and load the data (docs/DEPLOYMENT.md, step 1).
2. Push to the public GitHub repository, and commit on every remaining day.
3. Deploy (docs/DEPLOYMENT.md, step 2). Type `DATABASE_URL` and a new `GROQ_API_KEY` into Vercel yourself; do not reuse the key
   from development.
4. Verify the ⚠ items, run `python -m evals.run_conversations --base-url https://<app> --no-save`, and put the live URL in the
   README.
5. Try MCP Inspector, Cursor or Claude Desktop with a personal token from the Connect page.
6. Read `LEARNING_NOTES.md` (reading order in A2), then the code it points to. Practise with C10.
