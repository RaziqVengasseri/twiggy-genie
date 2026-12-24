# Twiggy Genie: architecture

Twiggy Genie lets a customer order food by chatting, either in Twiggy's own assistant (Genie) or in any
MCP-capable assistant. Every path reaches the same commerce engine, which is the only code allowed to change
carts and orders and which enforces every rule.

This document describes what is implemented. The original design proposal it grew from is kept at
`../ARCHITECTURE.md` (outside this repository folder).

## 1. System context

```mermaid
flowchart TB
    UI["React web app<br/>chat, voice, live cart, orders, connect"]
    EXT["Claude Desktop / Cursor / MCP Inspector"]
    EVAL["Graders and our eval runner"]
    GROQ["Groq<br/>gpt-oss-20b, Whisper"]
    subgraph APP["FastAPI app (one deployment)"]
        REST["REST API<br/>auth, profile, tokens, cart, orders, voice"]
        CHAT["Genie agent<br/>/api/chat, /api/chat/stream (SSE)"]
        MCP["MCP server /mcp<br/>stateless Streamable HTTP, bearer auth"]
        CORE["Commerce engine<br/>catalogue, rules, cart, approvals, orders, simulator"]
    end
    DB[("PostgreSQL (Neon)")]
    UI -->|httpOnly session cookie| REST
    UI -->|SSE| CHAT
    CHAT -->|official MCP client + agent token| MCP
    CHAT -->|intent JSON| GROQ
    REST -->|audio| GROQ
    EXT -->|personal bearer token| MCP
    EVAL -->|POST /api/eval/token| REST
    EVAL -->|eval bearer token| MCP
    EVAL -->|eval bearer token| CHAT
    MCP --> CORE
    REST --> CORE
    CORE --> DB
    CHAT -. conversation state .-> DB
```

## 2. Components

| Component | Code | Responsibility |
|---|---|---|
| Configuration | `backend/app/config.py` | Every threshold and secret comes from environment variables |
| Data model | `backend/app/models.py`, `alembic/` | 15 tables, constraints that protect money and orders |
| Seeding | `backend/app/seed.py` | Validates and loads 120 restaurants and 3,000 dishes with original ids; cleans injected text |
| Identity | `backend/app/auth/` | scrypt passwords; opaque tokens (session, personal, eval, agent) stored as SHA-256 hashes |
| Commerce engine | `backend/app/commerce/` | Search and ETA, diet and allergen rules, cart, budget approvals, previews, placement, simulator |
| MCP server | `backend/app/mcp_server/server.py` | 9 typed tools (8 required + `edit_cart`), structured errors, 401 without a valid token |
| Genie agent | `backend/app/agent/` | Hybrid controller: LLM extracts intent, Python decides and calls MCP |
| REST API | `backend/app/api/` | Browser endpoints, the eval-token contract, chat (JSON and SSE), voice |
| Frontend | `frontend/src/` | React 19 + Vite + Tailwind 4 |
| Evals | `backend/evals/run_evals.py` | Runs the 40 intents end to end and grades them with rules |

## 3. Ordering flow and the three approvals

```mermaid
sequenceDiagram
    actor U as Customer
    participant G as Genie (or any MCP client)
    participant M as MCP /mcp
    participant C as Commerce engine
    participant D as Postgres
    U->>G: "10 paneer dishes for the office"
    G->>M: search_restaurants (profile diet and allergens always applied)
    M->>C: search
    G->>M: add_to_cart(dish, 10)
    C-->>G: pending_approval (₹2,280 > default budget ₹400), cart unchanged
    G-->>U: Approve ₹2,280 for this order?
    U->>G: yes
    G->>M: add_to_cart(dish, 10, budget_approval_id)
    C->>D: write cart, version += 1
    G->>M: preview_order
    C->>D: confirmation bound to user, cart version, contents, total, address (5 min)
    G-->>U: preview card: Shall I place it?
    U->>G: yes
    G->>M: place_order(confirmation_id)
    C-->>G: needs_high_value_confirmation (> ₹2,000), no order
    G-->>U: Confirm once more?
    U->>G: yes
    G->>M: place_order(confirmation_id, high_value_approval_id)
    C->>D: one transaction: consume confirmation, insert order (UNIQUE), clear cart
    G-->>U: Order placed, ETA
```

| Approval | Issued by | Bound to | Consumed by |
|---|---|---|---|
| Budget | `add_to_cart` / `edit_cart` when an increase exceeds the default budget | exact change, cart version, amount | resubmitting the same change with `budget_approval_id` |
| Purchase | `preview_order` | user, cart version, contents hash, total, address hash; 5-minute expiry; single use | `place_order` |
| High value | first `place_order` when total > ₹2,000 | the preview id and the amount | second `place_order` |

Genie adds one more check in code: it only calls `place_order` when the user's latest message is a plain
yes, or a press of the Confirm button, answering the preview it showed. The model is not involved.

## 4. Genie: the hybrid workflow controller

```mermaid
flowchart TD
    A[Message or button] --> B{Question pending?}
    B -- plain yes/no --> C[Execute or drop that action: no LLM call]
    B -- otherwise --> D[Rule parser + one LLM JSON extraction]
    D --> E[Merge: hard constraints only get stricter]
    E --> F{Something to act on?}
    F -- no --> G[One clarifying question]
    F -- yes --> H[MCP: search / get_menu]
    H --> I{Exact, safe match?}
    I -- no --> J[Explain why + numbered safe alternatives]
    I -- yes --> K[MCP: add_to_cart]
    K --> L{status}
    L -- pending_approval --> M2[Ask budget approval]
    L -- applied --> N[MCP: preview_order → ask to confirm]
```

- **Model role:** language understanding only, as a JSON `Intent`. It never writes replies, never sees
  restaurant descriptions, and never decides whether an action is allowed.
- **Python role:** chooses filters, ranks candidates, decides whether to ask or act, handles every tool
  error, and builds replies from tool results.
- **Calls per turn:** one LLM call for an ordinary instruction, zero for confirmations, and at most one extra
  bounded call to rank already-safe candidates for qualitative requests ("light lunch").
- **Degradation:** without a key, or if the model fails, the rule parser alone handles the turn.

## 5. Data model

```mermaid
erDiagram
    USERS ||--|| PROFILES : has
    USERS ||--o{ AUTH_TOKENS : owns
    USERS ||--|| CARTS : has
    CARTS ||--o{ CART_ITEMS : contains
    RESTAURANTS ||--o{ DISHES : serves
    CART_ITEMS }o--|| DISHES : references
    USERS ||--o{ PENDING_ACTIONS : "budget / high-value approvals"
    USERS ||--o{ ORDER_CONFIRMATIONS : previews
    ORDER_CONFIRMATIONS ||--o| ORDERS : "UNIQUE confirmation_id"
    ORDERS ||--o{ ORDER_ITEMS : contains
    USERS ||--o{ CONVERSATIONS : chats
    CONVERSATIONS ||--o{ CHAT_MESSAGES : contains
```

Also present: `tool_call_logs` (every MCP call: tool, client kind, ok/error code, latency), `llm_call_logs` (tokens,
latency, cost) and `rate_limit_counters`.

Integrity enforced by the database itself:
- one cart per user;
- one line per dish per cart;
- positive quantities and prices;
- diet, kind and status enums;
- one order per confirmation (`UNIQUE orders.confirmation_id`).

## 6. Concurrency and transaction safety

| Risk | Protection |
|---|---|
| Two edits to the same cart | `carts.version` is SQLAlchemy's `version_id_col`; a stale writer gets CART_CONFLICT |
| Two placements with one confirmation | Conditional `UPDATE ... SET used_at WHERE used_at IS NULL`, then `UNIQUE(confirmation_id)`; tested with 4 parallel threads on Postgres → exactly 1 order |
| Retry after a timeout | A used confirmation returns the existing order (`already_placed`) |
| Cancelling as preparation starts | The cancel `UPDATE` also checks `preparing_at > now` |
| Holding locks across the network | The agent never keeps a DB transaction open while calling a tool |

## 7. Security

- **Credentials:** passwords use scrypt with a random salt. Tokens are 256-bit random values; only their
  SHA-256 hashes are stored, and each can be revoked.
- **Browser session:** an httpOnly, SameSite=Lax cookie (`Secure` in production).
- **MCP:** every request needs a bearer token (401 otherwise). The identity always comes from the verified
  token, never from request data.
- **Untrusted inputs:** tool arguments are schema-validated. Prices, addresses and users come from the
  database, never from the model.
- **Prompt injection:** restaurant descriptions are cleaned at seed time (8 injected descriptions found and
  neutralised) and marked untrusted. The structure makes injection harmless anyway: the address only ever
  comes from the profile, open status only from `is_open`, and a confirmation only from `preview_order`.
- **Rate limits:** login, eval tokens, chat and voice are rate-limited, with counters stored in Postgres.

## 8. Decisions and trade-offs

| Decision | Chosen | Alternative | Trade-off |
|---|---|---|---|
| Shape | Modular monolith (FastAPI) | Microservices | One deploy and one place for invariants vs independent scaling |
| Agent | Hybrid controller | Autonomous tool-calling loop | Predictable, 0–1 model calls per turn vs flexibility for novel plans |
| LLM | Groq gpt-oss-20b via OpenAI-compatible HTTP | Vendor SDK | Provider swap by configuration; we parse and validate JSON ourselves |
| Rules | Python functions on every write | Prompt instructions | Deterministic and testable; cannot be talked out of |
| MCP transport | Stateless Streamable HTTP, JSON responses | Stateful sessions / SSE streams | Any instance serves any request; no server push needed |
| Genie → tools | Real MCP client over in-process ASGI (or HTTP) | Direct function calls | Same path as external clients; evals test what graders test |
| Order status | Derived from persisted timestamps | Background worker | Serverless-friendly and deterministic |
| Search | SQL filters + word matching | Vector search | Exact constraints on a small structured catalogue; no embeddings cost |
| Auth tokens | Opaque, hashed, one table | JWT | Instant revocation; one lookup path |
| Voice | Push-to-talk → Whisper → editable text | Streaming speech-to-speech | Same safe text workflow; user corrects before anything happens |
| Evals | Rules over API state and traces | LLM judge | Reproducible and free; cannot judge tone |

## 9. Deployment

Vercel serves the built React app as static files and runs `api/index.py` (the FastAPI app) as one Python
function; Neon provides Postgres. See `docs/DEPLOYMENT.md`. These parts still need live verification on Vercel:
- ASGI lifespan support (`McpEndpoint` falls back to a per-request session manager);
- SSE streaming through the Python runtime;
- path rewrites to `/api/index`.
