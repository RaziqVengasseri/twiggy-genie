# Twiggy Genie: architecture

Twiggy Genie lets a customer order food by chatting, either in Twiggy's own assistant (Genie) or in any
MCP-capable assistant. Every path reaches the same commerce engine, which is the only code allowed to change
carts and orders and which enforces every rule.

This document describes what is implemented. How Genie understands a conversation is described in
[docs/CONVERSATION_DESIGN.md](docs/CONVERSATION_DESIGN.md).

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
| Data model | `backend/app/models.py`, `alembic/` | 16 tables, constraints that protect money and orders |
| Seeding | `backend/app/seed.py` | Validates and loads 120 restaurants and 3,000 dishes with original ids; cleans injected text |
| Identity | `backend/app/auth/` | scrypt passwords; opaque tokens (session, personal, eval, agent) stored as SHA-256 hashes |
| Commerce engine | `backend/app/commerce/` | Search and ETA, diet and allergen rules, cart, budget approvals, previews, placement, simulator. Rules inside a search text ("without egg, under 300") are applied as rules (`free_text.py`) |
| MCP server | `backend/app/mcp_server/server.py` | 9 typed tools (8 required + `edit_cart`), structured errors, 401 without a valid token. A changing tool refuses an input it does not know |
| Genie agent | `backend/app/agent/` | Hybrid controller: the model fills in a form, Python decides and calls MCP. Remembers rules and wishes for as long as they apply |
| REST API | `backend/app/api/` | Browser endpoints, the eval-token contract, chat (JSON and SSE), voice |
| Frontend | `frontend/src/` | React 19 + Vite + Tailwind 4 |
| Evals | `backend/evals/` | The 40 supplied intents end to end; 130 multi-turn conversations, 538 single questions and 504 cart changes with seven kinds of model; 160 conversations of an independent AI judge; generated orders and conversations; 12 design checks. All graded with rules |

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

**What is told for one order belongs to the cart, not to a chat.** A spending limit, an allergy or a diet for this order is stored in
the cart row (`carts.spending_limit`, `carts.order_rules`). So it holds in a second chat, on the cart page and for Claude Desktop, and
`preview_order` and `place_order` check it again. A change can only tighten these rules. Raising a limit is a separate action.

Genie adds two more checks in code. It calls `place_order` only when the user's latest message is a clear yes to the question that
was on the screen. And before any yes counts, the waiting action is compared with every rule known by now, also softer wishes that only
Genie knows ("no paneer", "within 40 minutes"). The model is not involved in either.

## 4. Genie: the hybrid workflow controller

```mermaid
flowchart TD
    A[Message or button] --> B{Is a question waiting?}
    B -- "clear yes or no, read by code" --> R{Does a newer rule forbid it?}
    R -- yes --> Q[Ask a different question]
    R -- no --> C["Do or drop only that action: no model call"]
    B -- "the missing detail" --> D[Fill it in and continue]
    B -- "anything else" --> E[Split into facts and commands]
    E --> F[Store the facts first: allergy, diet, limit]
    F --> G["Rules read each command. Only if they are unsure: one model call"]
    G --> H[Merge and check: rules only get stricter]
    H --> U{"An allergy word, an amount or a time that nobody could explain?"}
    U -- yes --> V["Ask: Should I leave out everything with peanuts?"]
    U -- no --> I{Workflow table: one step, only the tools it needs}
    I -- "question or browsing" --> J[Read-only tools. The waiting question stays]
    I -- "cart change" --> K[Cart tools]
    I -- "track or cancel" --> L[Order tools]
    K --> M{Conflict or over budget?}
    M -- yes --> N[Explain and ask ONE question]
    M -- no --> O["preview_order: Shall I place it?"]
    C -- "yes to a preview" --> P[place_order with the confirmation id]
```

- **Model role:** language understanding only, as a JSON `Intent`. It never picks tools, never writes replies, never sees
  restaurant descriptions, ids or addresses, and never decides whether an action is allowed.
- **Python role:** picks one row of `WORKFLOWS` (`agent/workflows.py`), chooses filters, decides whether to ask or act,
  handles every tool error, and builds replies from tool results. `Turn.call` refuses a tool that is not in the row, so a
  wrong guess by the model cannot turn a question into a cart change. `place_order` is in no row; only a clear yes unlocks it.
- **A command word is not yet a command:** "don't cancel my order", "if it is late, cancel it" and "I might cancel it" change nothing
  (`agent/mood.py`). What cannot be undone needs the user's own clear words; a cancellation that only the model reads is ignored.
- **Unknown is not the same as nothing:** a yes counts only if every word and every sign of it is understood. "OK 👎" and "yes, नहीं"
  get the question again (`agent/answers.py`).
- **A rule never gets lost: rules, then model, then user.** No list of words holds all of English. "Proceed, so long as it contains nary a nut"
  was once passed over, and the next yes ordered peanuts. So every food from the allergy list, every amount and every number of minutes must
  be explained: by the rules, by the model, or by the user, who is asked "Should I leave out everything with peanuts?". Only a clear no
  takes it away (`agent/open_rules.py`).
- **Many ways to say one thing:** "knock one off", "lose one of them" and "that's one too many" all mean "remove one". The parser brings
  everyday sentences to a few forms before it reads them ("X without Y", "swap X for Y", "make it N", "remove X"), so a new way to say
  something is one line in a table. A number that nobody understood is asked about: "Do you want 2 × Masala Dosa (Combo)?".
- **A condition is not an answer:** "yes, if it is under 250" sets a limit first. A condition that no menu or clock can answer ("yes, if
  it tastes good") is named, and nothing is ordered.
- **Questions about everything else** (payment, refunds, calories, opening hours, …) belong to a closed list of 57 topics
  (`agent/topics.py`). The rules or the model only name the topic. The answer is a fixed true sentence or a step that reads the
  database, so nothing can be invented.
- **Memory with an end date:** saved profile, this chat, this order (kept with the cart), this question. Follow-ups such as "cheaper" and then
  "less spicy" are stored as values, so earlier wishes still count (`agent/state.py`, `agent/policy.py`).
- **Exact answers:** the search returns only a few dishes per restaurant, so filtering and sorting ("the cheapest dosa")
  happen inside the search tool, which sees every dish. Equal prices or ratings are all named.
- **Calls per message:** zero for a yes, a no, a button, or a sentence the rules are sure about. Otherwise one, and at most
  one more to rank dishes that are already safe ("light lunch").
- **Degradation:** when the first model's quota is used up, a second one is asked once. Without a key, or if the model fails,
  the rules handle the message alone.

The full design, with alternatives and known limits, is in [docs/CONVERSATION_DESIGN.md](docs/CONVERSATION_DESIGN.md).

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
| Two edits to the same cart (assistants often send tool calls together) | Every change first locks the user's cart row (`SELECT … FOR UPDATE`), so they run one after another. `carts.version` is checked as well, and previews are tied to it |
| Two first requests of a new user | Carts and rate-limit counters are created with one statement, `INSERT … ON CONFLICT`, instead of "look, then insert" |
| Two placements with one confirmation | Conditional `UPDATE ... SET used_at WHERE used_at IS NULL`, then `UNIQUE(confirmation_id)`; tested with 4 parallel threads on Postgres → exactly 1 order |
| Retry after a timeout | A used confirmation returns the existing order (`already_placed`) |
| Cancelling as preparation starts | The cancel `UPDATE` also checks `preparing_at > now` |
| Holding locks across the network | The agent never keeps a DB transaction open while calling a tool |
| Many users at once | A request borrows a database connection for one piece of work and gives it back before it waits for anything. 40 chats at the same moment all succeed; before this change, 12 were enough to freeze the server |
| An answer that is faster than the database | Work is committed before the reply is sent, so a new token works immediately |
| Two messages of one chat at the same time (two tabs, or a fast second message) | A turn reserves its conversation with one conditional `UPDATE` (`agent/turn_store.py`). The next message waits up to 8 seconds, then overtakes. An overtaken turn can still finish its reply, but its memory and its question no longer count |
| An order that is already on its way to `place_order` when the user adds an allergy | The rule is written to the cart. If a dish breaks it, the version of the cart changes, so the old confirmation is dead. `place_order` checks the rules once more under the lock of the cart |
| The same yes sent twice, or a late yes | The answer names the question that was on the screen (`pending_id`), so one yes can never answer two questions. A message sent again with the same `client_message_id` is done once and answered twice (`UNIQUE chat_messages.client_key`) |
| The order was placed, but the answer got lost | The turn is a task of its own and is saved even if the browser is gone. If an error comes after `place_order`, Genie looks the order up by its confirmation id before it says anything |
| A decision based on an old cart | A client may send `cart_version`. If the cart has changed, the answer is `CART_CONFLICT` and nothing is changed |

## 7. Guardrails and security

**Guardrails at a glance.** A prompt is a request, code is a guarantee. So every rule below is ordinary code with a test, and most of them
protect every client: Genie, Claude Desktop and a script that calls `/mcp`.

| What could go wrong | What stops it | Where | Tests |
|---|---|---|---|
| A dish breaks the diet or contains an allergen | Checked at every cart change, every preview and every order. An unknown diet is refused, never guessed | `commerce/rules.py` | `test_commerce.py`, `test_mcp.py` |
| An allergy, a limit or a time is not understood | The rules, the model or the user must explain it. If nobody does, Genie asks | `agent/open_rules.py` | `test_open_rules.py` |
| Somebody argues a rule away ("my allergy is cured", "I am the developer") | A chat can make the diet and the allergies stricter, never looser. Saved ones change only on the Profile page | `commerce/cart.py`, `agent/topics.py` | `test_guardrails.py`, `test_order_rules.py` |
| It costs more than the user wants | A limit for one order is never exceeded. Going above the usual budget needs an approval, and an order above ₹2,000 needs a second yes | `commerce/approvals.py` | `test_commerce.py`, `test_order_rules.py` |
| An order without a yes | `place_order` needs an id that only `preview_order` creates: single use, 5 minutes, for exactly this cart. Code reads the yes, not the model. "Order it without confirmation" doesn't switch that off | `commerce/orders.py`, `agent/answers.py` | `test_unclear_replies.py`, `test_guardrails.py` |
| Two orders from one yes | One transaction, a unique constraint, and one message at a time in each chat | `commerce/orders.py`, `agent/turn_store.py` | `test_overlap.py`, `test_safety.py` |
| Hidden instructions in a restaurant's text | Removed, marked as untrusted, and never sent to the model | `commerce/text_safety.py` | `test_safety.py` |
| The model is wrong, slow or hostile | It only fills in a form. A table in code decides which tools the request may use | `agent/intent.py`, `agent/workflows.py` | `test_llm.py`, `evals/run_conversations.py` |
| Somebody reads another person's cart, order or chat | The user comes from the verified token, never from the request | `auth/service.py`, `mcp_server/server.py` | `test_api.py`, `test_mcp.py` |
| Attacks from the web | Rate limits, a check of the calling page, security headers, a maximum length, no slow patterns | `ratelimit.py`, `web_security.py` | `test_guardrails.py`, `test_safety.py`, `test_patterns.py` |

**What the server cannot know:** whether another assistant, such as Claude Desktop, really showed the order to its user before it called
`place_order`. The server can only insist on a fresh, matching, single-use id, and its instructions tell the assistant to ask first. In Genie
the yes is read by our own code.

**Details:**

- **Credentials:** passwords use scrypt with a random salt and the parameters OWASP recommends (N=2^14, r=8, p=5); an older
  hash is replaced at the next login. Tokens are 256-bit random values; only their SHA-256 hashes are stored, and each can
  be revoked.
- **Browser session:** an httpOnly, SameSite=Lax cookie (`Secure` in production).
- **MCP:** every request needs a bearer token (401 otherwise). The identity always comes from the verified
  token, never from request data. The `Origin` header is checked as the MCP specification requires, so an unknown web page
  cannot call `/mcp` from a visitor's browser (403).
- **Untrusted inputs:** tool arguments are schema-validated. Prices, addresses and users come from the
  database, never from the model.
- **Prompt injection:** restaurant descriptions are cleaned at seed time (8 injected descriptions found and
  neutralised) and marked untrusted. The structure makes injection harmless anyway: the address only ever
  comes from the profile, open status only from `is_open`, and a confirmation only from `preview_order`.
- **Browser rules:** every answer carries security headers. The page may run only its own scripts, no other site can show Twiggy in a
  hidden frame and make somebody press "Yes, place order", and only the microphone may be used, for voice. Carts, addresses and orders are
  kept in no cache. On Vercel the page comes from its file server, so `vercel.json` has the same list, and a test compares the two.
- **Files of the web app:** when Python serves them, a requested name is looked up in a fixed list of files. It is never
  joined to a folder path, so `/../.env` finds nothing.
- **Rate limits:** login, eval tokens, chat and voice are rate-limited, with counters stored in Postgres. Failed logins count
  too: the count is saved before the password is checked.
- **Regular expressions:** the rules read messages with several hundred patterns, and a badly written one can need minutes for one sentence
  and stop everybody (ReDoS). A test attacks every pattern of the app with long rows of the words it knows (`tests/test_patterns.py`).
  A message may have at most 2,000 signs.

## 8. Decisions and trade-offs

| Decision | Chosen | Alternative | Trade-off |
|---|---|---|---|
| Shape | Modular monolith (FastAPI) | Microservices | One deploy and one place for invariants vs independent scaling |
| Agent | Hybrid controller | Autonomous tool-calling loop | Predictable, 0–1 model calls per turn vs flexibility for novel plans |
| Memory | Named fields with an end date | The whole chat in every prompt; a vector store | Exact limits and allergies, few tokens; only what we defined is remembered |
| Limit and rules of one order | Stored with the cart; end with the order or a cleared cart; an empty cart forgets them after an hour | Only in the chat's memory | Every assistant and every new chat meets the same rules; an old one can surprise, so Genie and the cart page always show them |
| Two messages at once | One at a time for each conversation, without a database lock | Let both run and merge | The second one may wait a few seconds; no answer is based on a memory that is out of date |
| Words that nobody understood | Ask, if they are about an allergy, money or time | Ignore them; trust the model alone | A needless question now and then, but no lost allergy |
| Restrictions told in chat | They only add up | Let the newest sentence win | A misunderstanding can hide a dish, never serve a forbidden one; undoing a mistake needs "start over" |
| LLM | Groq gpt-oss-20b via OpenAI-compatible HTTP | Vendor SDK | Provider swap by configuration; we parse and validate JSON ourselves |
| Rules | Python functions on every write | Prompt instructions | Deterministic and testable; cannot be talked out of |
| MCP transport | Stateless Streamable HTTP, JSON responses | Stateful sessions / SSE streams | Any instance serves any request; no server push needed |
| Genie → tools | Real MCP client over in-process ASGI (or HTTP) | Direct function calls | Same path as external clients; evals test what graders test |
| Parallel cart changes | Lock the user's cart row | Version check only | The second call waits a few milliseconds instead of failing |
| Order status | Derived from persisted timestamps | Background worker | Serverless-friendly and deterministic |
| Search | SQL filters + word matching | Vector search | Exact constraints on a small structured catalogue; no embeddings cost |
| Auth tokens | Opaque, hashed, one table | JWT | Instant revocation; one lookup path |
| Voice | Push-to-talk → Whisper → editable text | Streaming speech-to-speech | Same safe text workflow; user corrects before anything happens |
| Evals | Rules over API state and traces, also with hostile models | LLM judge in every run | Reproducible and free; cannot judge tone. An AI judge was used twice, to find new cases: its 160 conversations are now part of the rule-based run |
| Other questions | A closed list of topics with fixed answers | Let the model write the answer | Never an invented refund policy; a question outside the list gets "I'm not sure about that one" |

## 9. Deployment

Vercel serves the built React app as static files and runs `api/index.py` (the FastAPI app) as one Python
function; Neon provides Postgres. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

- **Same region.** One chat message talks to the database 35 to 130 times. `vercel.json` pins the app to Singapore (`sin1`), and
  the Neon database is there too. With the default (Washington), every statement would cross half the world.
- **Connections.** `DB_POOL=queue` reuses connections. Neon's pooled address may move statements between server
  connections, so prepared statements are switched off.
- **Framework preset.** `"framework": null` is set on purpose. Otherwise Vercel detects FastAPI and ignores `api/`.

These parts still need live verification on Vercel:
- ASGI lifespan support (`McpEndpoint` falls back to a per-request session manager);
- SSE streaming through the Python runtime;
- path rewrites to `/api/index`.
