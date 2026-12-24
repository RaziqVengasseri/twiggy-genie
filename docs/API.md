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
- Every tool acts as the token's user, in that user's city, with their diet, allergens, limits and budget
  enforced by the server.

| Tool | Inputs | Output (structuredContent) |
|---|---|---|
| `search_restaurants` | `query?`, `cuisine?`, `veg_only?`, `max_price?`, `min_rating?`, `max_eta_minutes?`, `min_spice?`, `max_spice?`, `exclude_allergens?`, `include_closed?`, `limit?`, `match_all_words?` | `results[]` (restaurant + matching dishes with `eta_minutes`), `constraints`, `excluded` counts, `note` |
| `get_menu` | `restaurant_id` | `restaurant`, `orderable`, `not_orderable_reason`, `dishes[]` with `allowed_for_user` and `blocked_reasons` |
| `add_to_cart` | `dish_id`, `quantity=1`, `max_total?`, `replace_cart=false`, `budget_approval_id?` | `status` (`applied` / `pending_approval`), `message`, `cart`, `approval?` |
| `edit_cart` | `action` (`set_quantity` / `remove` / `clear` / `replace`), `dish_id?`, `quantity?`, `new_dish_id?`, `replace_cart?`, `max_total?`, `budget_approval_id?` | same as `add_to_cart` |
| `view_cart` | none | `items[]`, `total`, `eta_minutes`, `budget`, `pending_approval?` |
| `preview_order` | none | `confirmation_id`, `expires_at`, `items`, `total`, `eta_minutes`, `delivery_address`, `high_value`, `requires_second_confirmation`, `instructions` |
| `place_order` | `confirmation_id`, `high_value_approval_id?` | `status` (`placed` / `already_placed` / `needs_high_value_confirmation`), `order?`, `approval?` |
| `track_order` | `order_id?` (latest if omitted) | `status`, `timeline[]`, `minutes_remaining`, `cancellable`, items, total |
| `cancel_order` | `order_id` | the cancelled order |

Error codes (in `content[0].text` as JSON, with `isError: true`):

- Lookups: `DISH_NOT_FOUND`, `RESTAURANT_NOT_FOUND`, `ORDER_NOT_FOUND`.
- Where and what: `RESTAURANT_CLOSED`, `DIFFERENT_CITY`, `DIET_VIOLATION`, `ALLERGEN_VIOLATION`.
- Cart: `CART_HAS_OTHER_RESTAURANT`, `INVALID_QUANTITY`, `ITEM_NOT_IN_CART`, `CART_EMPTY`, `CART_CONFLICT`.
- Money: `SPENDING_LIMIT_EXCEEDED`, `BUDGET_APPROVAL_REQUIRED`.
- Approvals: `APPROVAL_NOT_FOUND`, `APPROVAL_EXPIRED`, `APPROVAL_MISMATCH`.
- Confirmations: `CONFIRMATION_NOT_FOUND`, `CONFIRMATION_EXPIRED`, `CONFIRMATION_INVALIDATED`.
- Cancellation: `ORDER_ALREADY_CANCELLED`, `CANCELLATION_NOT_ALLOWED`.
- Other: `UNAUTHENTICATED`, `INTERNAL_ERROR`.

### Approval protocol for any MCP client

1. `add_to_cart` returns `pending_approval`. Nothing has changed yet. Ask the user to approve `approval.amount`,
   then repeat the same call with `budget_approval_id`.
2. Call `preview_order`, show the preview to the user, and wait for an explicit yes.
3. Call `place_order(confirmation_id)`. Above ₹2,000 it returns `needs_high_value_confirmation`: ask again, then call
   `place_order(confirmation_id, high_value_approval_id)`.

## REST API (browser and scripts)

Authentication: the `twiggy_session` httpOnly cookie (browser) or `Authorization: Bearer` (session, personal or
eval token).

| Method and path | Purpose |
|---|---|
| `POST /api/auth/register` | Create an account and profile (sets the session cookie) |
| `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me` | Session management |
| `PUT /api/profile` | Update city, address, diet, allergens and budget (invalidates open previews) |
| `GET/POST /api/tokens`, `DELETE /api/tokens/{id}` | Personal MCP tokens (plain text is shown once, at creation) |
| `GET /api/cart`, `POST /api/cart/items`, `POST /api/cart/edit` | Cart panel (the same engine and rules as MCP) |
| `POST /api/approvals/{id}/decline` | Decline a pending budget approval |
| `GET /api/orders`, `GET /api/orders/{id}`, `POST /api/orders/{id}/cancel` | Orders page |
| `GET /api/restaurants/search`, `GET /api/restaurants/{id}/menu` | Browsing |
| `POST /api/chat` | One Genie turn and its JSON result (`reply`, `cards`, `trace`, `usage`, `pending`) |
| `POST /api/chat/stream` | The same turn as SSE: `status`, `tool_call`, `tool_result`, `cart`, `cart_cleared`, `delta`, `message`, `done`, `error` |
| `GET /api/conversations`, `GET /api/conversations/{id}` | Chat history |
| `POST /api/voice/transcribe` | Multipart audio → `{text}` (Groq Whisper; 503 without a key) |
| `GET /api/health`, `GET /api/meta` | Health and reference data |

Interactive OpenAPI docs: `/docs`.
