# Deployment (Vercel + Neon, ₹0)

Status: the configuration is written and the Vercel entry point imports correctly locally. **It has not yet been
deployed**; the steps below still need a live run. Items marked ⚠ must be verified on the real deployment.

## 1. Database: Neon

1. Create a Neon project (free plan) in a region close to India (e.g. Singapore).
2. Copy two connection strings:
   - **pooled** (host contains `-pooler`) for the app;
   - **direct** for migrations.
3. From your machine, in `backend/`:

   ```bash
   python -m venv .venv && .venv/Scripts/pip install -r requirements.txt   # Windows path; use .venv/bin on macOS/Linux
   set DATABASE_URL=postgresql+psycopg://USER:PASSWORD@DIRECT_HOST/neondb?sslmode=require
   alembic upgrade head
   python -m app.seed          # 120 restaurants, 3,000 dishes (validated)
   python -m app.seed_demo     # optional demo logins
   ```

## 2. App: Vercel

1. Push the repository to GitHub (public, as the brief requires) and import it into Vercel.
2. Vercel reads `vercel.json`:
   - builds the frontend (`frontend/dist`) and serves it statically;
   - runs `api/index.py` (FastAPI) as a Python function, installing the root `requirements.txt`;
   - rewrites `/api/*` and `/mcp` to the function, and everything else to the SPA.
3. Set these environment variables (Project → Settings → Environment Variables):

| Variable | Value |
|---|---|
| `DATABASE_URL` | Neon **pooled** URL, `postgresql+psycopg://...-pooler.../neondb?sslmode=require` |
| `DB_POOL` | `null` (let Neon's pooler pool connections) |
| `GROQ_API_KEY` | your Groq key (free tier). Without it, Genie uses the rule parser and voice is disabled |
| `PUBLIC_BASE_URL` | `https://<your-app>.vercel.app` |
| `COOKIE_SECURE` | `true` |
| `CORS_ORIGINS` | `https://<your-app>.vercel.app` |
| `SIM_TIME_SCALE` | `1.0` (or `0.2` to make demos faster) |

4. Deploy, then check:
   - `GET /api/health` → `{"status":"ok","restaurants":120,"dishes":3000,...}`
   - `POST /api/eval/token` → `{"token": ...}`
   - MCP Inspector against `https://<app>/mcp` with the token: the 9 tools are listed, and calls work.
   - ⚠ SSE: the chat should stream tool calls and text. If Vercel buffers the stream, the UI still works (events
     arrive together at the end of the turn).
   - ⚠ Lifespan: if Vercel does not run ASGI lifespan events, `McpEndpoint` creates a per-request session manager
     automatically. Confirm that `/mcp` works.
   - ⚠ Function duration: chat turns are 1–3 tool calls plus at most 2 LLM calls; `maxDuration` is set to 60 s.
   - Open the site in an incognito window: register, order, track.
5. Keep it up until 31 January: the free plans can pause idle databases (the first request may be slower). Check
   Groq free-tier limits before the walkthrough.

## Alternative: a single always-on server

`uvicorn app.main:app` with `FRONTEND_DIST_DIR=../frontend/dist` serves the API, MCP and the built UI from one
process (any VM or container host). This is how the app was verified locally.
