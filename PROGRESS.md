# Twiggy Genie: implementation progress

This file is the recovery point. Read it first if a session is interrupted.

Last updated: 2026-12-26, night. **Everything is built and tested locally**, including the reworked Genie agent
(`docs/CONVERSATION_DESIGN.md`), the real Groq models, voice and a real MCP client (MCP Inspector). **The Neon database is
ready.** On 25 and 26 December every kind of question, command and cart change was tried, and all findings of an independent AI judge
were fixed. What remains needs the author: the deployment on Vercel, study, and the submission (27 December, 11:59 PM IST).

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
| 2 Database | Done | Alembic 0001; seed validates 120/3,000 (8 injected descriptions flagged); idempotent. Loaded on Neon (Singapore) on 24 Dec, every row compared with the files |
| 3 Authentication | Done | `test_api.py` (register, login, logout, profile, tokens, eval contract, isolation) |
| 4 Commerce engine | Done | `test_commerce.py` |
| 5 MCP server | Done | `test_mcp.py` (official client); MCP Inspector 2.13.0 on the command line and in its web page |
| 6 Genie agent | Done, reworked 24 Dec, hardened 25 and 26 Dec | `test_understanding.py`, `test_mood.py`, `test_unclear_replies.py`, `test_allergies.py`, `test_policy.py`, `test_llm.py`, `test_agent.py`, `test_conversations.py`, `test_judged.py`, `test_questions.py`, `test_made_up_orders.py`, `test_made_up_talks.py`, `test_suggestions.py` |
| 7 Frontend | Done | `npm run build` OK; manual browser run: login → order → confirm → track |
| 8 Voice | Done | `test_voice.py`; two spoken sentences with the real Whisper model gave the right limit and the right allergy |
| 9 Tests and evals | Done | see the test results below |
| 10 Documentation | Done | README, ARCHITECTURE (Mermaid), docs/API.md, docs/DEPLOYMENT.md, AI_USAGE.md, LEARNING_NOTES.md |

## Test results (2026-12-26)

- `pytest`: SQLite **1,441 passed, 6 skipped** (they need Postgres); Postgres **1,447 passed**.
- MCP Inspector: 33 of 33 checks, locally (26 December) and with the app on Neon (24 December). It found mistakes first; see `HISTORY.md`.
- `python -m evals.run_evals --offline`: **40/40, 0 violations**, 3.85 tool calls, 142 ms per request.
- `python -m evals.run_evals --output live` (real `gpt-oss-20b`, 26 December): **40/40, 0 violations**, 8 model calls, $0.0013.
- `python -m evals.run_conversations`: **130/130** in the three normal situations, **0 unsafe turns** in all seven.
- `… --judged`: the 90 conversations of an independent AI judge: **90/90** (the version it judged: 71 passed, 4 partly, 15 failed).
- `… --questions`: **307/307** chats with 511 questions; `… --cart-commands`: **504/504**. 0 unsafe turns in all seven situations.
- `python -m evals.made_up_orders --seed 1 --sentences 24000 --chats 1000`: 1 of 24,000 sentences misread (one dish name); 0 broken rules in 1,000 real chats.
- `python -m evals.made_up_talks` (seeds 31 and 32, 720 conversations each): **0 with a wrong cart**.
- `… --modes live` with the real models: `gpt-oss-20b` **128/130** (26 December), `gpt-oss-120b` 86/88 (earlier code);
  **0 unsafe turns** in both. The misses are in `backend/evals/results/HISTORY.md`.
- `python -m evals.check_ai_design`: **12/12**. 40 chats at the same moment: all answered in 4.6 s.

## Needs live verification

- Vercel deployment: lifespan support, SSE streaming and rewrites (see docs/DEPLOYMENT.md, items marked ⚠).
- Claude Desktop or Cursor with a personal token. MCP Inspector works; these two were not opened yet.
- `run_evals --model-reads-all`: the model reads all 40 requests alone. Needs about 50 of the 100 free calls of a day.

## Known issues and assumptions

- ETA uses haversine distance at 20 km/h; profile locations default to the city centre (no geocoding).
- `is_open` alone decides availability; `open_hours` is informational.
- DNS-rebinding host checks are off unless `MCP_ALLOWED_HOSTS` is set; bearer tokens protect every call.
- G2 preference memory, G3 pushed tracking, Hinglish, group orders and weather were deferred by decision.
- Git: branch `main`, pushed to the public repository on GitHub on 24 December.

## Local environment on this machine

- Backend venv: `backend/.venv`. Frontend deps: `frontend/node_modules`. Build output: `frontend/dist`.
- A private Postgres 18 cluster at `twiggy-genie/.pgdata` on port 54329 (trust auth, git-ignored), with databases
  `twiggy` (seeded, demo users) and `twiggy_test`. Restart it with `pg_ctl -D .pgdata -o "-p 54329" start`.
- `backend/.env` (git-ignored) points at that database and serves the built UI from FastAPI on port 8000.
- The launch settings for the preview are kept only on this machine, one folder above the project.

## Exact next steps for the author

Everything must be submitted before **27 December, 11:59 PM IST**. After that the links are locked.

1. Push the commits of 25 and 26 December. Vercel reads the code from GitHub, so this comes first.
2. In Neon, reset the database password (project → branch → Postgres database → Roles → menu of the role → Reset password),
   because the old one was used during development. Copy the new pooled address from "Connect".
3. Create a new key at Groq, for the same reason, and delete the old one after the deployment works.
4. Deploy (docs/DEPLOYMENT.md, step 2). Type `DATABASE_URL` and `GROQ_API_KEY` into Vercel yourself.
5. Verify the ⚠ items, run `python -m evals.run_conversations --base-url https://<app> --ids C01 C09 C30 C41 --no-save`, and put
   the live URL in the README.
6. Try the live `/mcp` with MCP Inspector (docs/API.md has the commands), and Cursor or Claude Desktop with a personal token.
   Test the microphone on the live site, and open the site in a private window.
7. Read `LEARNING_NOTES.md` (reading order in A2), then the code it points to. Practise with C10.
8. Submit the form with the live link, the repository and the 3-line description (C10). Keep Vercel, Neon and Groq active until
   31 January.
