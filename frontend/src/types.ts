// Types mirror the backend's Pydantic models (app/commerce/views.py, app/api/schemas.py).

export interface Profile {
  city: string;
  address_line: string;
  lat: number;
  lng: number;
  location_is_approximate: boolean;
  diet: "veg" | "eggetarian" | "nonveg" | "jain";
  allergens: string[];
  unverifiable_allergens: string[];
  default_budget: number | null;
}

export interface User {
  id: string;
  email: string | null;
  display_name: string;
  kind: string;
  profile: Profile | null;
}

export interface Meta {
  cities: { name: string; lat: number; lng: number }[];
  diets: string[];
  allergens: string[];
  mcp_url: string;
  high_value_threshold: number;
  voice_enabled: boolean;
}

export interface CartLine {
  dish_id: string;
  name: string;
  unit_price: number;
  quantity: number;
  line_total: number;
  spice_level: number;
  veg_type: string;
  allergens: string[];
  prep_minutes: number;
}

export interface ApprovalRequest {
  approval_id: string;
  kind: "budget_approval" | "high_value_approval";
  amount: number;
  expires_at: string;
  message: string;
}

export interface Cart {
  restaurant_id: string | null;
  restaurant_name: string | null;
  items: CartLine[];
  item_count: number;
  total: number;
  version: number;
  eta_minutes: number | null;
  budget: {
    default_budget: number | null;
    spending_limit: number | null;
    approved_override: number | null;
    within_budget: boolean;
  };
  order_rules: { diet: string | null; exclude_allergens: string[] }; // told for this order, in any chat or app
  pending_approval: ApprovalRequest | null;
}

export interface CartMutation {
  status: "applied" | "pending_approval";
  message: string;
  cart: Cart;
  approval: ApprovalRequest | null;
}

export interface Preview {
  expires_at: string;
  restaurant_id: string;
  restaurant_name: string;
  items: CartLine[];
  total: number;
  eta_minutes: number;
  delivery_address: string;
  delivery_city: string;
  high_value: boolean;
  requires_second_confirmation: boolean;
}

export interface TimelineStep {
  status: string;
  at: string;
  reached: boolean;
}

export interface Order {
  order_id: string;
  status: "PLACED" | "ACCEPTED" | "PREPARING" | "OUT_FOR_DELIVERY" | "DELIVERED" | "CANCELLED";
  restaurant_id: string;
  restaurant_name: string;
  items: { dish_id: string; name: string; unit_price: number; quantity: number; line_total: number }[];
  total: number;
  delivery_address: string;
  placed_at: string;
  eta_minutes: number;
  minutes_remaining: number;
  cancellable: boolean;
  timeline: TimelineStep[];
  cancelled_at: string | null;
}

export interface DishOption {
  dish_id: string;
  name: string;
  price: number;
  spice_level: number;
  veg_type: string;
  allergens: string[];
  prep_minutes: number;
  rating: number;
  eta_minutes: number | null;
  restaurant_id: string;
  restaurant_name: string;
  cuisine: string;
}

export type ChatCard =
  | { type: "options"; options: DishOption[] }
  | { type: "preview"; preview: Preview }
  | { type: "approval"; kind: "budget" | "high_value"; amount: number; budget?: number | null }
  | { type: "order"; order: Order }
  | { type: "cart"; cart: Cart };

export interface TraceEntry {
  tool: string;
  args: Record<string, unknown>;
  ok: boolean;
  error_code: string | null;
  latency_ms: number;
  summary: string;
}

export interface Usage {
  llm_calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  tool_calls: number;
  latency_ms: number;
  intent_source: string;
}

// What Genie keeps in mind, grouped by how long it lasts (backend/app/agent/policy.py).
export interface ChatContext {
  saved: { diet: string; allergens: string[]; default_budget: number | null; city: string };
  chat: string[];
  order: string[];
  wishes: string[];
  restaurant: string | null;
}

export interface ChatRequest {
  message: string;
  conversation_id: string | null;
  action: "confirm" | "decline" | null;
  pending_id: string; // the question on the screen ("" for none), so a late "yes" can't answer a newer one
  client_message_id: string; // the server works on an id only once, so sending it again is safe
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  text: string;
  cards: ChatCard[];
  trace: TraceEntry[];
  usage?: Usage | null;
  status?: string;
  streaming?: boolean;
  pending?: string | null; // the question this reply ends with
  quickReplies?: string[];
  unsent?: ChatRequest; // the connection broke, so "Try again" sends exactly this once more
}

export interface PersonalToken {
  id: string;
  label: string;
  created_at: string | null;
  last_used_at: string | null;
  revoked_at: string | null;
  token?: string | null;
}
