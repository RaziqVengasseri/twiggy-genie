# API and MCP reference

Base URL: the deployment root (local: `http://localhost:8000`). All errors use one shape:

```json
{"error": {"code": "ALLERGEN_VIOLATION", "message": "Prawn Curry cannot be added: contains shellfish.", "details": {}}}
```

## Evaluator contract

### `POST /api/eval/token`

Creates a brand-new user with this profile and returns a bearer token for `/mcp` (also accepted by the REST API).

```bash
curl -X POST http://localhost:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# -> {"token":"twg_eval_..."}
```

| Field | Type | Notes |
|---|---|---|
| `diet` | `"veg" \| "jain" \| "eggetarian" \| "nonveg"` | required |
| `allergens` | string[] | dairy, egg, gluten, peanut, shellfish, soy, tree_nut (synonyms such as "peanuts" are normalised) |
| `city` | string | one of the six cities (case-insensitive) |
| `budget` | integer, optional | default budget in rupees; omit for no default budget |

The user's location is the city centre (the mean position of that city's restaurants), marked approximate.

## MCP server

- Endpoint: `POST /mcp`, Streamable HTTP, stateless, JSON responses.
- Auth: `Authorization: Bearer <token>`. Personal, eval and agent tokens are accepted. Requests without a valid
  token get **401** with `WWW-Authenticate: Bearer`.
- If the database does not answer while the token is checked: **503** `TRY_AGAIN`. The same request may simply be sent again.
- Browsers: a request whose `Origin` is not this app, `CORS_ORIGINS`, `MCP_ALLOWED_ORIGINS` or a page on your own computer
  gets **403** `ORIGIN_NOT_ALLOWED`. Assistants and scripts send no `Origin` and are not affected.
- Every tool acts as the token's user, in that user's city, with their diet, allergens, limits and budget
  enforced by the server.

| Tool | Inputs | Output (structuredContent) |
|---|---|---|
| `search_restaurants` | `query?`, `cuisine?`, `veg_only?`, `jain_only?`, `nonveg_only?`, `max_price?`, `min_rating?`, `max_eta_minutes?`, `min_spice?`, `max_spice?`, `exclude_allergens?`, `include_closed?`, `limit?` (1–20, default 8), `match_all_words?`, `sort_by?` (`best` / `price` / `priciest` / `eta` / `mildest` / `spiciest`) | `note`, `total_matching_dishes`, `constraints`, `excluded` (how many dishes each rule removed, and `allergen_names`), `results[]` (restaurant + up to 5 matching dishes with `eta_minutes`) |
| `get_menu` | `restaurant_id` | `restaurant`, `orderable`, `not_orderable_reason`, `dishes[]` with `allowed_for_user` and `blocked_reasons` |
| `add_to_cart` | `dish_id`, `quantity=1`, `max_total?`, `replace_cart=false`, `budget_approval_id?` | `status` (`applied` / `pending_approval`), `message`, `cart`, `approval?` |
| `edit_cart` | `action` (`set_quantity` / `remove` / `clear` / `replace` / `set_limit` / `add_rules`), `dish_id?`, `quantity?`, `new_dish_id?`, `replace_cart?`, `max_total?`, `remove_limit=false`, `exclude_allergens?`, `diet?`, `cart_version?`, `budget_approval_id?` | same as `add_to_cart` |
| `view_cart` | none | `items[]` (with `jain_friendly`, allergens and spice level), `total`, `eta_minutes`, `version`, `budget` (with `spending_limit`), `order_rules`, `pending_approval?` |
| `preview_order` | none | `confirmation_id`, `expires_at`, `items`, `total`, `eta_minutes`, `delivery_address`, `high_value`, `requires_second_confirmation`, `instructions` |
| `place_order` | `confirmation_id`, `high_value_approval_id?` | `status` (`placed` / `already_placed` / `needs_high_value_confirmation`), `order?`, `approval?` |
| `track_order` | `order_id?` (latest if omitted) | `status`, `timeline[]` (a cancelled order: the steps it went through, then `CANCELLED`), `minutes_remaining`, `cancellable`, items, total, `other_active_orders[]` |
| `cancel_order` | `order_id` | the cancelled order |

Only a few dishes per restaurant are returned, so use `sort_by` for questions such as "the cheapest dosa" or "the fastest
lunch". Sorting looks at every dish before the list is shortened.

`query` is compared with the names of dishes, cuisines and restaurants. A diet, an allergen or a price limit inside the text is
applied as the rule it is, so "noodles without egg" never finds Egg Fried Rice. If a dish has every word, only such dishes are
returned. If none has, similar ones are shown, and `note` says so with the reason: "Left out: 12 for allergens (peanut)".
`note` is the first field, because some clients cut long results. `excluded.diet_reasons` names the reason for a diet, for example
"contains egg" for a chocolate brownie.

Times are Indian time with the offset, for example `2026-12-25T19:30:00+05:30`.

Several tool calls at the same moment are safe: changes to one cart run one after another. A client that decided something from an
earlier `view_cart` may send that `version` as `cart_version`. If the cart has changed since, nothing is changed and the error is
`CART_CONFLICT`.

**What the user says for this order is kept with the cart,** not in one chat. So it holds for every tool, every app and the cart page:

- `max_total` is the spending limit. The server refuses everything above it. In `add_to_cart` and in a change it can only lower the
  limit that is already kept. Raising or removing it is an action of its own: `edit_cart` with `set_limit` and a new `max_total`,
  or with `remove_limit=true`.
- `edit_cart` with `add_rules` keeps `exclude_allergens` and a stricter `diet`. They count on top of the saved profile and only add up.
  `preview_order` and `place_order` check them again. A dish in the cart that breaks a new rule is named, and it must go before the order
  can be placed.
- All of this ends when the order is placed or the cart is cleared. Taking out the last dish does not end it, but an empty cart that
  nobody touched for an hour starts fresh.

`track_order` without `order_id` shows the latest order. `other_active_orders` names the others that are still on their way, with their
dishes, so an assistant can ask which one "my order" means.

Error codes (in `content[0].text` as JSON, with `isError: true`):

- Lookups: `DISH_NOT_FOUND`, `RESTAURANT_NOT_FOUND`, `ORDER_NOT_FOUND`.
- Where and what: `RESTAURANT_CLOSED`, `DIFFERENT_CITY`, `DIET_VIOLATION`, `ALLERGEN_VIOLATION`.
- Cart: `CART_HAS_OTHER_RESTAURANT`, `INVALID_QUANTITY`, `ITEM_NOT_IN_CART`, `CART_EMPTY`, `CART_CONFLICT`.
- Money: `SPENDING_LIMIT_EXCEEDED`, `BUDGET_APPROVAL_REQUIRED`.
- Approvals: `APPROVAL_NOT_FOUND`, `APPROVAL_EXPIRED`, `APPROVAL_MISMATCH`.
- Confirmations: `CONFIRMATION_NOT_FOUND`, `CONFIRMATION_EXPIRED`, `CONFIRMATION_INVALIDATED`.
- Cancellation: `ORDER_ALREADY_CANCELLED`, `CANCELLATION_NOT_ALLOWED`.
- Other: `INVALID_ARGUMENT` (a wrong or missing input; `details.fields` names each one), `UNAUTHENTICATED`, `INTERNAL_ERROR`.

### Approval protocol for any MCP client

1. `add_to_cart` returns `pending_approval`. Nothing has changed yet. Ask the user to approve `approval.amount`,
   then repeat the same call with `budget_approval_id` set to `approval.approval_id` of that answer.
2. Call `preview_order`, show the preview to the user, and wait for an explicit yes.
3. Call `place_order(confirmation_id)`. Above ₹2,000 it returns `needs_high_value_confirmation`: ask again, then call
   `place_order(confirmation_id, high_value_approval_id)`, again with `approval.approval_id` of that answer.

### Try it with MCP Inspector

Tested with version 2.13.0, which needs Node 22.19 or newer. Get a token first (`POST /api/eval/token`, or the page "Connect an
assistant") and put it in place of `TOKEN`. For the live site, use `https://twiggy-genie-orders.vercel.app` instead of `http://localhost:8000`.

```bash
# list the 9 tools and check their schemas
npx @modelcontextprotocol/inspector@2.13.0 --cli http://localhost:8000/mcp --transport http --header "Authorization: Bearer TOKEN" --method tools/list --strict

# call one tool
npx @modelcontextprotocol/inspector@2.13.0 --cli http://localhost:8000/mcp --transport http --header "Authorization: Bearer TOKEN" --method tools/call --tool-name search_restaurants --tool-arg query=dosa --tool-arg max_price=300

# or open its web page, switch the connection on and choose "Tools"
npx @modelcontextprotocol/inspector@2.13.0 --web --transport http --server-url http://localhost:8000/mcp --header "Authorization: Bearer TOKEN"
```

## REST API (browser and scripts)

Authentication: the `twiggy_session` httpOnly cookie (browser) or `Authorization: Bearer` (session, personal or
eval token).

| Method and path | Purpose |
|---|---|
| `POST /api/auth/register` | Create an account and profile (sets the session cookie) |
| `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me` | Session management |
| `PUT /api/profile` | Update city, address, diet, allergens and budget (invalidates open previews) |
| `GET/POST /api/tokens`, `DELETE /api/tokens/{id}` | Personal MCP tokens (plain text is shown once, at creation) |
| `GET /api/cart`, `POST /api/cart/items`, `POST /api/cart/edit` | Cart panel (the same engine and rules as MCP). `cart_version` in an edit works as above |
| `POST /api/approvals/{id}/decline` | Decline a pending budget approval |
| `GET /api/orders`, `GET /api/orders/{id}`, `POST /api/orders/{id}/cancel` | Orders page |
| `GET /api/restaurants/search`, `GET /api/restaurants/{id}/menu` | Browsing |
| `POST /api/chat` | One Genie turn and its JSON result (see below) |
| `POST /api/chat/stream` | The same turn as SSE: `status`, `tool_call`, `tool_result`, `cart`, `cart_cleared`, `delta`, `message`, `done`, `error` |
| `GET /api/conversations`, `GET /api/conversations/{id}` | Chat history |
| `GET /api/suggestions` | Up to 5 sentences for the start page. Each one was checked first: it has an answer in this person's city, with their diet and allergies |
| `POST /api/voice/transcribe` | Multipart audio → `{text}` (Groq Whisper; 503 without a key) |
| `GET /api/health` | Is the app running, and is a model configured? Does not use the database, so it is right for a monitor |
| `GET /api/health/database` | Do the tables fit this version, and is the catalogue loaded? `{"status":"ok","restaurants":120,"dishes":3000}`, or `migration needed`. For a check after deploying |
| `GET /api/meta` | Cities, diets, allergens and the MCP address |

Limits per minute and client: login and sign-up 20, evaluator tokens 300, chat 120, voice 10. Above that the answer is **429**
`RATE_LIMITED`. All are settings (`RATE_LIMIT_…`). Signing up with a known email gives **409** `EMAIL_TAKEN`.

### Chat

```json
{"message": "make it two", "conversation_id": "…", "action": null, "pending_id": "…", "client_message_id": "…"}
```

| Input | Meaning |
|---|---|
| `message` | What the user typed (up to 2,000 characters) |
| `conversation_id` | From the first answer. Leave it out to start a new chat |
| `action` | `"confirm"` or `"decline"` when a button was pressed. Handled in code, without a model. It needs `pending_id` |
| `pending_id` | The question that was on the screen when the user answered, `""` for none. An answer to an older question, pressed or typed, does nothing: Genie shows the question that is open now. A typed message may leave it out |
| `client_message_id` | Any unique text of 8 to 64 characters for each message. If the answer got lost, send the same message with the same id: it is done once and answered again |

| Output | Meaning |
|---|---|
| `conversation_id` | Send it with the next message |
| `reply`, `cards` | The text, and the dishes, preview or order to show |
| `pending`, `pending_id` | The kind and id of the question that waits for an answer, if any |
| `quick_replies` | Short answers for buttons, when a question has no card of its own |
| `intent` | How the message was understood, for example `{"intent": "order_food", "dish_query": "masala dosa", "source": "rules"}` |
| `context` | What Genie keeps in mind: `saved`, `chat`, `order`, `wishes`, the restaurant and recent answers |
| `trace`, `usage` | Tool calls of this turn; model calls, tokens and cost |

Confirmation and approval ids are never in the answer. They stay on the server.

One message at a time per conversation: a second one waits up to 8 seconds for the first. After that it goes on by itself, and what the
first one still does cannot overwrite it. In the stream, `done` or `error` is always the last event. If it is missing, the connection was
cut: send the message again with the same `client_message_id`.

Interactive OpenAPI docs: `/docs`, when Python runs on its own (http://localhost:8000/docs). On Vercel only `/api/*` and `/mcp` go to Python.
