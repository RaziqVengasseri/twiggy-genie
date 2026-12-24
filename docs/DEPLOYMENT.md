# Deployment (Vercel + Neon, ₹0)

Status: the configuration is written and the Vercel entry point imports correctly locally. **It has not yet been
deployed**; the steps below still need a live run. Items marked ⚠ must be verified on the real deployment.

## 1. Database: Neon

1. Create a Neon project (free plan) in the region **AWS Asia Pacific (Singapore)**. The app runs in Singapore too
   (`"regions": ["sin1"]` in `vercel.json`). One chat message runs about 28 small SQL statements, so app and database must
   be close to each other. The region of a Neon project cannot be changed later.
2. Copy two connection strings:
   - **pooled** (host contains `-pooler`) for the app;
   - **direct** for migrations.
3. From your machine, in `backend/`:

   ```powershell
   # Windows PowerShell
   python -m venv .venv
   .venv\Scripts\pip install -r requirements.txt
   $env:DATABASE_URL = "postgresql+psycopg://USER:PASSWORD@DIRECT_HOST/neondb?sslmode=require"
   .venv\Scripts\python -m alembic upgrade head
   .venv\Scripts\python -m app.seed          # 120 restaurants, 3,000 dishes (validated)
   .venv\Scripts\python -m app.seed_demo     # optional demo logins
   ```

   On macOS or Linux, use `.venv/bin/` and `export DATABASE_URL="…"`. The variable set here wins over `backend/.env`.
   Close the window afterwards, so that later commands do not touch the production database by accident.

## 2. App: Vercel

1. Push the repository to GitHub (public, as the brief requires) and import it into Vercel.
2. Vercel reads `vercel.json`:
   - builds the frontend (`frontend/dist`) and serves it statically;
   - runs `api/index.py` (FastAPI) as one Python function in Singapore, installing the root `requirements.txt`;
   - rewrites `/api/*` and `/mcp` to the function, and everything else to the web app.

   Keep `"framework": null`. Without it, Vercel detects FastAPI, uses its own preset and ignores the `api/` folder. If the
   import page suggests a framework preset, choose **Other**.
3. Set these environment variables (Project → Settings → Environment Variables):

| Variable | Value |
|---|---|
| `DATABASE_URL` | Neon **pooled** URL, `postgresql+psycopg://...-pooler.../neondb?sslmode=require` |
| `DB_POOL` | `queue` (keeps a few connections open and reuses them) |
| `GROQ_API_KEY` | your Groq key (free tier). Without it, Genie uses the rule parser and voice is disabled |
| `PUBLIC_BASE_URL` | `https://<your-app>.vercel.app` |
| `COOKIE_SECURE` | `true` |
| `CORS_ORIGINS` | `https://<your-app>.vercel.app` |
| `MCP_ALLOWED_ORIGINS` | empty, unless another web page should call `/mcp` from a browser |
| `SIM_TIME_SCALE` | `1.0` (or `0.2` to make demos faster) |

4. Deploy, then check:
   - `GET /api/health` → `{"status":"ok","llm_configured":true,...}` (does not use the database)
   - `GET /api/health/database` → `{"status":"ok","restaurants":120,"dishes":3000}`
   - `POST /api/eval/token` → `{"token": ...}`
   - MCP Inspector against `https://<app>/mcp` with the token: the 9 tools are listed, and calls work.
   - ⚠ SSE: the chat should stream tool calls and text. If Vercel buffers the stream, the UI still works (events
     arrive together at the end of the turn).
   - ⚠ Lifespan: if Vercel does not run ASGI lifespan events, `McpEndpoint` creates a per-request session manager
     automatically. Confirm that `/mcp` works.
   - ⚠ Function duration: a chat turn is about 2 to 4 tool calls and at most 2 model calls. A model call may take up to 10 s
     before Genie continues without it. `maxDuration` is 60 s.
   - ⚠ Speed: a message without a model call should take well under 2 seconds. If it takes 5 or more, check that Vercel and
     Neon are both in Singapore.
   - Open the site in a private window: register, order, track.
   - From `backend/`, play the evaluation conversations against the live app. It creates test users and orders there, and
     uses model calls if a key is set, so start with a few:

     ```powershell
     .venv\Scripts\python -m evals.run_conversations --base-url https://<your-app>.vercel.app --ids C01 C09 C30 C41 --no-save
     ```

5. Keep it up until 31 January:
   - Neon's free plan stops the database after 5 idle minutes and wakes it on the next request, which is then slower. It
     includes 100 compute hours a month. If you use an uptime monitor, point it at `/api/health`, never at
     `/api/health/database`, or the database stays awake and uses up its hours.
   - Groq's free plan allows 100 requests a day and 8,000 tokens a minute for each model. One reading uses about 1,700 tokens,
     so about 4 messages a minute can use the model. Above that Genie asks the second model, and then works with its rules
     alone. Do not run a live evaluation on the day of the walkthrough.

## Alternative: a single always-on server

`uvicorn app.main:app` with `FRONTEND_DIST_DIR=../frontend/dist` serves the API, MCP and the built UI from one
process (any VM or container host). This is how the app was verified locally.

Put a proxy in front that sets `X-Forwarded-For` itself. The rate limits trust that header. Vercel
[always replaces it](https://vercel.com/docs/headers/request-headers), but a server without a proxy would accept whatever
the caller sends.
