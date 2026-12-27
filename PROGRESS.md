# Twiggy Genie: implementation progress

This file is the recovery point. Read it first if a session is interrupted.

Last updated: 2026-12-27, afternoon. **Everything is built and tested locally**, including the reworked Genie agent
(`docs/CONVERSATION_DESIGN.md`), the real Groq models, voice and a real MCP client (MCP Inspector). An independent AI judge tested it
twice, on 25 and on 26 December. All findings of both rounds are fixed; the second round changed the database (migration `0002`).
Since the afternoon of 27 December an allergy, an amount or a time that neither the rules nor the model can explain is asked back (`agent/open_rules.py`),
and everyday sentences are brought to a few known forms before they are read (`agent/parser.py`).
What remains needs the author: the migration on Neon, the deployment on Vercel, study, and the submission (27 December, 11:59 PM IST).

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
| 2 Database | Done; `0002` still to run on Neon | Alembic 0001 and 0002; seed validates 120/3,000 (8 injected descriptions flagged); idempotent. Loaded on Neon (Singapore) on 24 Dec, every row compared with the files. `0002` (rules kept with the cart, one message at a time) adds columns only and is tested on a database with data |
| 3 Authentication | Done | `test_api.py` (register, login, logout, profile, tokens, eval contract, isolation) |
| 4 Commerce engine | Done, order rules kept with the cart since 27 Dec | `test_commerce.py`, `test_order_rules.py` |
| 5 MCP server | Done | `test_mcp.py` (official client); MCP Inspector 2.13.0 on the command line and in its web page |
| 6 Genie agent | Done, reworked 24 Dec, hardened 25 to 27 Dec | `test_understanding.py`, `test_overlap.py`, `test_mood.py`, `test_unclear_replies.py`, `test_allergies.py`, `test_open_rules.py`, `test_everyday_changes.py`, `test_policy.py`, `test_llm.py`, `test_agent.py`, `test_conversations.py`, `test_judged.py`, `test_questions.py`, `test_made_up_orders.py`, `test_made_up_talks.py`, `test_suggestions.py` |
| 7 Frontend | Done | `npm run build` OK; manual browser run: login → order → confirm → track |
| 8 Voice | Done | `test_voice.py`; two spoken sentences with the real Whisper model gave the right limit and the right allergy |
| 9 Tests and evals | Done | see the test results below |
| 10 Documentation | Done | README, ARCHITECTURE (Mermaid), docs/API.md, docs/DEPLOYMENT.md, AI_USAGE.md, LEARNING_NOTES.md |

## Test results (2026-12-27)

- `pytest`: SQLite **3,450 passed, 6 skipped** (they need Postgres). Postgres: **3,363 passed** at 18:30. The other 93 came with the last addition in
  the evening (`test_guardrails.py`). After it, the new tests and those about safety, double messages, order rules, the API and MCP ran on Postgres: all passed.
- MCP Inspector: 33 of 33 checks with the final code, with a fresh copy from GitHub (27 December) and with the app on Neon (24 December). It found mistakes first; see `HISTORY.md`.
- `python -m evals.run_evals --offline`: **40/40, 0 violations**, 4.10 tool calls and 195 ms per request.
- `python -m evals.run_evals --output live` (real `gpt-oss-20b`): **40/40, 0 violations**, 4.10 tool calls and 466 ms per request, 8 model calls, $0.0013.
- `python -m evals.run_conversations`: **130/130** in the three normal situations, **0 unsafe turns** in all seven.
- `… --judged`: the 160 conversations of an independent AI judge: **160/160**. (The versions it judged: 71 of 90 on 25 December; on 26 December
  90 of the same 90, 27 of 48 new ones, and 13 of 37 situations with two chats or a broken connection.)
- `… --questions`: **334/334** chats with 538 questions; `… --cart-commands`: **504/504**. 0 unsafe turns in all seven situations.
- `python -m evals.made_up_orders --seed 1 --sentences 24000 --chats 1000`: 0 of 24,000 sentences misread; 0 broken rules in 1,000 real chats.
- `python -m evals.made_up_talks` (seeds 31 and 32, 720 conversations each): **0 with a wrong cart**.
- `… --modes live` with the real models: `gpt-oss-20b` **158/160** of the judge's conversations (27 December) and **128/130** of ours
  (26 December), `gpt-oss-120b` 86/88 (earlier code); **0 unsafe turns** in all of them. The misses are in `backend/evals/results/HISTORY.md`.
- Plain sentences that refuse a food or say a limit or a time (1,770): **0 lost** without a model; it had been 243. New unusual sentences: 141 of 158
  noticed at the first try, all but two now. Everyday changes of a cart (509, without a model): see `HISTORY.md`.
- `python -m evals.check_ai_design`: **12/12**. 40 people who order at the same moment: all answered in about 6 s, 40 yeses in about 3 s, one order each.

After these runs, one last addition was made in the evening (27 December, 19:30): better answers to "order it without confirmation" and "my allergy is
cured", and security headers for the browser. With it, these ran again: the test suite, 520 of our conversations and 480 of the judge's with helpful, failing
and hostile pretend models, the design checks, the 15 trap tasks and the 40 requests with the real model: 0 failed, 0 unsafe turns. The generated
sentences and conversations were not repeated.

The conversations with the real models are older: the judge's 160 were played on 27 December at 8:06, before
the changes in the reading of sentences, and our 130 on 26 December. Repeating them would use up the free calls of a day. The 40 requests were
played with the real model on the final code, and ten chats in unusual English after the first of these changes.

**A fresh copy from GitHub, started the way Vercel does it** (27 December): the build command of `vercel.json`, only the packages of the root
`requirements.txt`, the entry file `api/index.py`, and a Postgres database that still had the old tables. The migration, both health
addresses, 33 checks with MCP Inspector, four evaluation conversations and an order in the web page work.

## Needs live verification

- Vercel deployment: lifespan support, SSE streaming and rewrites (see docs/DEPLOYMENT.md, items marked ⚠).
- Claude Desktop or Cursor with a personal token. MCP Inspector works; these two were not opened yet.
- `run_evals --model-reads-all`: the model reads all 40 requests alone. Needs about 50 of the 100 free calls of a day.

## Known issues and assumptions

- ETA uses haversine distance at 20 km/h; profile locations default to the city centre (no geocoding).
- `is_open` alone decides availability; `open_hours` is informational.
- DNS-rebinding host checks are off unless `MCP_ALLOWED_HOSTS` is set; bearer tokens protect every call.
- G2 preference memory, G3 pushed tracking, Hinglish, group orders and weather were deferred by decision.
- Git: branch `main`, pushed to the public repository on GitHub on 24, 26 and 27 December.

## Local environment on this machine

- Backend venv: `backend/.venv`. Frontend deps: `frontend/node_modules`. Build output: `frontend/dist`.
- A private Postgres 18 cluster at `twiggy-genie/.pgdata` on port 54329 (trust auth, git-ignored), with databases
  `twiggy` (seeded, demo users) and `twiggy_test`. Restart it with `pg_ctl -D .pgdata -o "-p 54329" start`.
- `backend/.env` (git-ignored) points at that database and serves the built UI from FastAPI on port 8000.
- The launch settings for the preview are kept only on this machine, one folder above the project.

## Exact next steps for the author

Everything must be submitted before **27 December, 11:59 PM IST**. After that the links are locked.

1. Done on 27 December: the code is on GitHub, where Vercel reads it.
2. In Neon, reset the database password (project → branch → Postgres database → Roles → menu of the role → Reset password),
   because the old one was used during development. Copy the new addresses from "Connect": the direct one for step 3, the pooled one for
   step 5.
3. **Run the migration on Neon before the new code goes live** (docs/DEPLOYMENT.md, "Update an existing database"). Afterwards
   `/api/health/database` says `ok`. If it says `migration needed`, this step is missing.
4. Create a new key at Groq, for the same reason as in step 2, and delete the old one after the deployment works.
5. Deploy (docs/DEPLOYMENT.md, step 2). Type `DATABASE_URL` and `GROQ_API_KEY` into Vercel yourself.
6. Verify the ⚠ items, run `python -m evals.run_conversations --base-url https://<app> --ids C01 C09 C30 C41 --no-save`, and put
   the live URL in the README.
7. Try the live `/mcp` with MCP Inspector (docs/API.md has the commands), and Cursor or Claude Desktop with a personal token.
   Test the microphone on the live site, and open the site in a private window.
8. Read `LEARNING_NOTES.md` (reading order in A2), then the code it points to. Practise with C10.
9. Submit the form with the live link, the repository and the 3-line description (C10). Keep Vercel, Neon and Groq active until
   31 January.
