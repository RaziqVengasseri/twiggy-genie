# Twiggy Genie technology choices

**Recommendation for Round 2** · Keep one React client, one Python application and one PostgreSQL database. Give the language model a narrow role in understanding the customer. Give the commerce service final authority over every transaction.

This decision uses the existing implementation, a 20–35 hour solo build window and a ₹0 spending limit. The browser and backend have been checked locally. Vercel, Neon and Groq are deployment targets pending live verification.

The [architecture](../ARCHITECTURE.md) explains the request paths. The [API reference](API.md) defines the contract. The tables below explain why each dependency is worth keeping and what would justify replacing it.

## 1. Where a request goes

Consider “make it two” after one ₹343 dosa has been selected.

1. React sends the message and conversation ID. A spoken message first becomes an editable transcript.
2. FastAPI authenticates the customer. Genie reads the pending question and prior selection. The Python parser and, when available, the language model extract the quantity change.
3. The official MCP client calls `edit_cart` through the authenticated MCP endpoint. This ninth tool supplements the eight names required by the organisers.
4. The commerce service calculates ₹686 from the stored price. With a ₹500 saved limit, it records a pending change and leaves the original cart untouched.
5. The browser receives the tool result and question over a response stream. Approving this edit still leaves the separate purchase preview and confirmation ahead.

An external client starts at step 3. It encounters the same budget and dietary rules even during a Genie model outage.

## 2. Web, chat and voice

| Choice | How it works here | Alternative and decision |
| --- | --- | --- |
| [React](https://react.dev/learn) 19 and TypeScript | Components render the cart, preview and chat from server results. TypeScript checks event and response shapes during development. React hooks own local UI state. | Next.js is useful for server-rendered public pages. Most of this app is an authenticated, interactive screen. Keep the Python backend as the one server application. Add Redux only if cross-screen state becomes difficult to follow. |
| [Vite](https://vite.dev/guide/) 8, Node 24 and npm | Node runs the development and build tools. Vite proxies local API calls and builds static assets for deployment. The npm lockfile makes installations repeatable. | A custom bundler configuration adds work. Node is unnecessary as a second production API server. |
| [Tailwind CSS](https://tailwindcss.com/docs/installation/using-vite) 4 | The Vite plugin generates CSS for the utility classes used by the components. | CSS Modules work well for isolated styles. A component suite is more useful when the app needs many complex controls. Keep the existing styling. |
| [Fetch response streams](https://developer.mozilla.org/en-US/docs/Web/API/Fetch_API/Using_Fetch#streaming_the_response_body) and server-sent events | The browser posts a turn to `/api/chat/stream`. FastAPI sends tool activity, cart updates, reply chunks and completion events over that response. The Python controller generates the displayed text from results. | Native EventSource is designed for a GET stream. Fetch handles the POST body and stream together. WebSockets become attractive for continuous two-way communication. Optional proactive tracking is a separate feature. |
| [MediaRecorder](https://developer.mozilla.org/en-US/docs/Web/API/MediaRecorder), [Whisper Large V3 Turbo](https://console.groq.com/docs/speech-to-text) and [SpeechSynthesis](https://developer.mozilla.org/en-US/docs/Web/API/SpeechSynthesis) | Record a short clip, pass it through FastAPI to Groq, return editable text and speak the confirmed app response through a browser voice. Keep typing available. | [Browser-only recognition](https://developer.mozilla.org/en-US/docs/Web/API/SpeechRecognition) has uneven support. Live speech-to-speech would require a second conversation integration. Audio goes to Groq and [browser voices may be local or remote](https://developer.mozilla.org/en-US/docs/Web/API/SpeechSynthesisVoice/localService). |

## 3. Backend, identity and MCP

| Choice | How it works here | Alternative and decision |
| --- | --- | --- |
| Python 3.13, [FastAPI](https://fastapi.tiangolo.com/features/) and Uvicorn | FastAPI routes requests, injects the authenticated user and streams replies. Uvicorn serves the ASGI app locally. ASGI is the interface between the Python application and its server. | Django is attractive when its admin, auth and ORM are central. Flask can serve the API but would need more integration for this typed, async workflow. |
| Pydantic 2, pydantic-settings and python-multipart | Validate request bodies and proposed intents, load typed environment settings and parse voice uploads. A valid quantity still needs a separate business check. | Handwritten checks duplicate contracts across endpoints. A dataclass alone does not validate incoming JSON at runtime. |
| Server-side sessions and opaque bearer tokens | The browser uses an HttpOnly cookie. Personal, evaluation and short-lived agent credentials identify users at the MCP boundary. The database stores token digests for lookup and revocation. | JWTs reduce lookups in distributed systems but require a separate revocation strategy. Managed auth can handle sign-in, but the competition still requires fresh evaluation users. |
| Password storage | Keep Python's salted scrypt for this project with a stronger, versioned policy before public use. Preserve existing logins when upgrading. | A maintained Argon2id implementation is OWASP's first choice for a new password store. For this existing app, upgrading scrypt avoids an additional dependency. See the release checks below. |
| [Official Python MCP SDK](https://py.sdk.modelcontextprotocol.io/run/) 2.4.0 | One client and server library handles tool discovery, typed calls and Streamable HTTP at `/mcp`. Stateless transport lets each request use a different app instance. PostgreSQL holds the business state. | The standalone FastMCP distribution has a different API. The official SDK renamed its high-level class to [MCPServer](https://py.sdk.modelcontextprotocol.io/migration/). Handwritten JSON-RPC would add protocol maintenance. |
| HTTPX and the SDK's HTTPX2 transport | `httpx` calls Groq and supports mocked provider responses. The MCP client uses `httpx2` through an in-process ASGI transport or a network URL. The in-process route still runs MCP and authentication. | A direct Python call to commerce would skip the MCP contract. Real network tests remain essential because an in-process call cannot exercise public routing or forwarding of headers. |

## 4. Agent, search and persistence

| Choice | How it works here | Alternative and decision |
| --- | --- | --- |
| Python workflow and [Groq GPT-OSS 20B](https://console.groq.com/docs/model/openai/gpt-oss-20b) | Ask for a JSON intent, validate it with Pydantic and merge it with the rule parser. For an open-ended request, the model may rank an already eligible shortlist. Python selects tools and handles approvals. | A free-running tool loop gives the model more planning freedom but less predictable quota use. LangGraph is useful if resumable workflows grow substantially. A second provider adds another set of failure cases. |
| SQL plus Python predicates | SQL restricts the search to a city and optionally a restaurant. Python checks eligibility and ranks up to 500 dishes in a city. Recheck hard restrictions on writes. | Embeddings can improve subjective matching. They cannot establish a dish's declared allergens or price. Move more predicates into indexed SQL if measured search costs grow. |
| Python math and persisted timestamps | The delivery estimate uses the longest preparation plus straight-line travel at an assumed speed. Missing coordinates use the mean restaurant location in the city. Tracking compares stored milestone times against the current clock. | Routing APIs improve road estimates but require an external dependency. Celery and Redis become worthwhile if status changes must actively trigger side effects. |
| [PostgreSQL](https://www.postgresql.org/docs/current/tutorial-transactions.html) | A transaction consumes the confirmation, creates the order and clears the cart together. A unique confirmation reference prevents a second order from the same preview. | SQLite makes local tests fast but has different concurrency behaviour. MongoDB can support transactions, but this project already models ownership, joins and uniqueness relationally. |
| [SQLAlchemy](https://docs.sqlalchemy.org/en/20/orm/session_basics.html), [Psycopg](https://www.psycopg.org/psycopg3/docs/) and [Alembic](https://alembic.sqlalchemy.org/en/latest/tutorial.html) | SQLAlchemy maps objects and manages transactions. Psycopg carries PostgreSQL queries. Alembic versions the schema. Short sessions avoid holding connections during model requests. | Raw SQL gives finer control at the cost of more manual mapping. An async database layer is a future option if profiling shows blocking database work limits concurrency. |

## 5. Hosting, testing and cost

| Choice | Why it fits | Alternative or boundary |
| --- | --- | --- |
| [Vercel](https://vercel.com/docs/frameworks/backend/fastapi) Hobby | Serve Vite assets and direct `/api/*` and `/mcp` to one Python entry point. Keep browser sessions on the same origin. The project config allows 60 seconds per function. | Use only if the project fits [Hobby terms](https://vercel.com/legal/terms). [Render Free](https://render.com/docs/free) can run Uvicorn directly but sleeps after 15 idle minutes, which risks first-request delays. |
| [Neon Free](https://neon.com/pricing) | Managed PostgreSQL. Use Neon's [pooled endpoint](https://neon.com/docs/connect/connection-pooling) for the app with SQLAlchemy NullPool and a direct connection for schema migrations. | Supabase is an alternative if hosted authentication, storage or realtime features become priorities. Neon currently lists 100 compute-unit hours per project monthly and 1 GB of database storage. |
| pytest, Ruff, TypeScript and Vite | Exercise commerce and API behaviour, lint Python, check browser types and verify the production bundle. SQLite supports fast feedback. PostgreSQL covers concurrent checkout. | Browser automation can extend coverage for microphone permissions, SSE and cart interactions. It cannot replace direct MCP and transaction tests. |
| Python eval runner and [MCP Inspector](https://modelcontextprotocol.io/docs/tools/inspector) | Evaluate actual cart and order outcomes through `/api/chat`. Use Inspector independently against the deployed bearer-protected endpoint. | A second LLM judge could assess tone but adds cost and variability to checks that have exact outcomes. |

**Cost target.** Stay on free plans. The [Groq free-plan table](https://console.groq.com/docs/rate-limits) lists 10 requests per minute and 100 per day for each selected model. GPT-OSS also has token limits and Whisper has audio limits. Account limits can differ. Forty cases at three language requests per case would require 120 requests. Count actual provider attempts, tokens and fallbacks in live evaluations. A free-plan bill comes to ₹0 within allowances. Estimated equivalent paid usage is a separate metric.

## 6. What to verify before submission

These checks remain open. The stack decision does not change runtime configuration.

1. **Provider and pricing.** Run with a real Groq key. Check model calls, fallback counts, transcript quality and latency. The [current configuration](../backend/app/config.py) assumes USD 0.10 input and USD 0.50 output per million tokens. The [Groq model catalogue](https://console.groq.com/docs/models) currently lists USD 0.17 and USD 0.36 for uncached input and output. Refresh rates before reporting estimates and account for transcription separately.
2. **Voice upload size.** The backend allows 5,000,000 audio bytes. Vercel's [default request limit](https://vercel.com/docs/functions/limitations) is 4.5 MB for the entire request. Use a 4,000,000-byte clip cap in both the browser and backend to leave space for multipart encoding, unless the deployed limit is explicitly raised.
3. **Authentication and transport.** Review [password storage](../backend/app/auth/security.py) against [OWASP guidance](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html). Current scrypt settings fall below its recommended profiles. Preserve old logins through versioned verification when upgrading. The [MCP server](../backend/app/mcp_server/server.py) defaults to disabled host checks and turns origin validation off even with a host list. Configure trusted hosts and enforce [MCP Origin validation](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports#streamable-http), including the in-process host where needed.
4. **Public routing.** Exercise `POST /api/eval/token`, all nine tools, status updates and an incognito sign-in through the deployed URL. Check that the SPA fallback never handles `/mcp`, tool events arrive progressively and the database survives cold starts. Keep the application accessible through 31 January.

## Local evidence

The stack review reran the Python dependency check, TypeScript check and production frontend build successfully. The isolated SQLite suite passed 59 tests and skipped the PostgreSQL concurrency test. The in-process offline evaluation passed 40/40, including eight catalogue gaps, with zero reported violations, 3.85 tool calls per case and zero model calls. This establishes the offline baseline. It leaves live language quality, transcription, PostgreSQL concurrency on the target database and public deployment unverified.

The exact dependencies are in the [backend pins](../backend/requirements.txt), [deployment pins](../requirements.txt), [development tools](../backend/requirements-dev.txt) and [frontend lockfile](../frontend/package-lock.json). See the [deployment guide](DEPLOYMENT.md) for the hosting procedure.
