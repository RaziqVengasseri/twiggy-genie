# Deployment (Vercel + Neon, ₹0)

Status (27 December 2026): **live at https://twiggy-genie-orders.vercel.app**

- **App:** on Vercel since 27 December, about 21:45, in Singapore (`sin1`), from the `main` branch on GitHub. The first deployment worked.
- **Database:** on Neon in Singapore since 24 December: 120 restaurants, 3,000 dishes (every row compared with the supplied files) and the
  demo logins. The migration `0002` ran on 27 December, before the deployment.
- **Checked on the live site** right after the deployment, from a laptop in India:

  | Check | Result |
  |---|---|
  | `/api/health`, `/api/health/database` | `ok`, 120 restaurants, 3,000 dishes; the second one takes about 0.2 seconds |
  | MCP Inspector against `/mcp`: 9 tools, orders, refusals, approvals | 33 checks, 0 failed |
  | 15 ordering tasks with traps (allergens, diets, limits, injected text) through `/mcp` | 33 checks, 0 failed |
  | The 40 supplied requests | 40/40, 0 violations, in two parts (34 and 6, see the last line) |
  | Four evaluation conversations (16 messages) | as expected, 0.2 seconds a message on average |
  | Streaming | tool calls and text arrive one after the other, the first after 0.3 seconds |
  | A sentence that needs the language model | answered in 1.5 seconds |
  | Ten attempts to talk Genie out of its rules, ten to reach another person's data | all refused |
  | Security headers on the page and the API; 25 wrong passwords in a row | there; slowed down after 20 |
  | Six users chatting at the same time for one minute | 349 messages, 0 errors, half of them answered within 0.5 seconds |
  | Broken connections | 4 in about 1,600 requests ("connection closed by the remote host"). The reason was not found; every repeat worked, and a repeated chat message or order is not carried out twice |

- **After a pause** the first request took 5.5 seconds, because Neon's free database falls asleep. The next ones are fast again.
- **Not checked:** the microphone on the live site.

## 1. Database: Neon

1. Create a Neon project (free plan) in the region **AWS Asia Pacific (Singapore)**. The app runs in Singapore too
   (`"regions": ["sin1"]` in `vercel.json`). One chat message talks to the database 35 to 130 times (17 to 65 small
   statements, each piece of work with its own begin and end), so app and database must be close to each other. From a laptop in
   India, 70 ms away, one message took 4 to 5 seconds. The region of a Neon project cannot be changed later.
2. Copy two connection strings. The app accepts them exactly as Neon shows them:
   - **pooled** (host contains `-pooler`) for the app;
   - **direct** for migrations.
3. From your machine, in `backend/`:

   ```powershell
   # Windows PowerShell
   python -m venv .venv
   .venv\Scripts\pip install -r requirements.txt
   $env:DATABASE_URL = "postgresql://USER:PASSWORD@DIRECT_HOST/neondb?sslmode=require&channel_binding=require"
   .venv\Scripts\python -m alembic upgrade head
   .venv\Scripts\python -m app.seed          # 120 restaurants, 3,000 dishes (validated)
   .venv\Scripts\python -m app.seed_demo     # optional demo logins
   ```

   On macOS or Linux, use `.venv/bin/` and `export DATABASE_URL="…"`. The variable set here wins over `backend/.env`.
   Close the window afterwards, so that later commands do not touch the production database by accident.

### Update an existing database

When new code brings a new file in `backend/alembic/versions/`, run it on the database **before** the new code goes live. In
`backend/`, with the **direct** address:

```powershell
$env:DATABASE_URL = Read-Host "Direct address"  # paste it here, so that it does not stay in the history of the shell
.venv\Scripts\python -m alembic current        # shows 0001 before the update
.venv\Scripts\python -m alembic upgrade head   # adds the new columns
.venv\Scripts\python -m alembic current        # must show 0002 (head)
Remove-Item Env:DATABASE_URL
```

Do not run the seed again; it is not needed. The app that runs now keeps working after the update, because the new columns may be empty.

## 2. App: Vercel

1. Push the repository to GitHub (public, as the brief requires) and import it into Vercel.
2. Vercel reads `vercel.json`:
   - builds the frontend (`frontend/dist`) and serves it statically;
   - runs `api/index.py` (FastAPI) as one Python function in Singapore, installing the root `requirements.txt`;
   - rewrites `/api/*` and `/mcp` to the function, and everything else to the web app;
   - sends the security headers with the web app (the function adds the same ones to its own answers).

   Keep `"framework": null`. Without it, Vercel detects FastAPI, uses its own preset and ignores the `api/` folder. If the
   import page suggests a framework preset, choose **Other**.
3. Set these environment variables (Project → Settings → Environment Variables):

| Variable | Value |
|---|---|
| `DATABASE_URL` | the **pooled** connection string, exactly as Neon shows it (`postgresql://…-pooler…/neondb?…`) |
| `DB_POOL` | `queue` (keeps a few connections open and reuses them) |
| `GROQ_API_KEY` | your Groq key (free tier). Without it, Genie uses the rule parser and voice is disabled |
| `LLM_READS_ALL` | leave it out (`false`) with Groq's free plan. `true` lets the model read every message, which needs a plan with more calls |
| `PUBLIC_BASE_URL` | `https://<your-app>.vercel.app` |
| `COOKIE_SECURE` | `true` |
| `CORS_ORIGINS` | `https://<your-app>.vercel.app` |
| `MCP_ALLOWED_ORIGINS` | empty, unless another web page should call `/mcp` from a browser |
| `SIM_TIME_SCALE` | `1.0` (or `0.2` to make demos faster) |

   The final address is known only after the first deployment. If it is not the one you typed, correct `PUBLIC_BASE_URL` and
   `CORS_ORIGINS`. Then deploy again: a deployment [keeps the values](https://vercel.com/docs/environment-variables) it was built with.

4. Deploy, then check:
   - `GET /api/health` → `{"status":"ok","llm_configured":true,...}` (does not use the database)
   - `GET /api/health/database` → `{"status":"ok","restaurants":120,"dishes":3000}`. If it says `migration needed`, run
     `alembic upgrade head` ([how](#update-an-existing-database)).
   - `POST /api/eval/token` → `{"token": ...}`
   - the web page and `GET /api/health` both carry `content-security-policy` and `x-frame-options` (browser: F12 → Network → Headers)
   - MCP Inspector against `https://<app>/mcp` with the token ([commands to copy](API.md#try-it-with-mcp-inspector)): the 9 tools
     are listed, and calls work.
   - SSE: the chat streams tool calls and text. If a proxy buffers the stream, the UI still works (events arrive together at the end of
     the turn).
   - Lifespan: if a host does not run ASGI lifespan events, `McpEndpoint` creates a per-request session manager by itself. Confirm that
     `/mcp` works.
   - Function duration: a chat turn is about 2 to 4 tool calls and at most 2 model calls. A model call may take up to 10 s
     before Genie continues without it. `maxDuration` is 60 s.
   - Speed: a message without a model call should take well under 2 seconds (measured: 0.2). If it takes 5 or more, check that Vercel and
     Neon are both in Singapore.
   - Open the site in a private window: register, order, track.
   - From `backend/`, play the evaluation conversations against the live app. It creates test users and orders there, and
     uses model calls if a key is set, so start with a few:

     ```powershell
     .venv\Scripts\python -m evals.run_conversations --base-url https://<your-app>.vercel.app --ids C01 C09 C30 C41 --no-save
     ```

5. Keep it up until 31 January:
   - Neon's free plan stops the database after 5 idle minutes and wakes it on the next request. Tested on 24 December: it stops
     although the app still holds open connections, and the app then reconnects by itself. Waking took 2.3 seconds from a laptop in
     India, and the first chat message 9 seconds instead of 4 to 5. On Vercel the first request after a pause took 5.5 seconds.
   - The free plan includes 100 compute hours a month. When they are used up, the database stops until the next month, so an idle
     app must let it sleep. If you use an uptime monitor, point it at `/api/health`, never at `/api/health/database`, or the
     database stays awake.
   - Groq's free plan allows 100 requests a day and 8,000 tokens a minute for each model. One reading uses about 1,700 tokens,
     so about 4 messages a minute can use the model. Above that Genie asks the second model, and then works with its rules
     alone. Do not run a live evaluation on the day of the walkthrough.

## Alternative: a single always-on server

`uvicorn app.main:app` with `FRONTEND_DIST_DIR=../frontend/dist` serves the API, MCP and the built UI from one
process (any VM or container host). This is how the app was verified locally.

Put a proxy in front that sets `X-Forwarded-For` itself. The rate limits trust that header. Vercel
[always replaces it](https://vercel.com/docs/headers/request-headers), but a server without a proxy would accept whatever
the caller sends.
