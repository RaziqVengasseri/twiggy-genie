// Thin fetch wrapper. The session lives in an httpOnly cookie, so no token handling happens in JavaScript.
import type { Cart, CartMutation, ChatContext, Meta, Order, PersonalToken, User } from "./types";

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(path, {
    credentials: "same-origin",
    ...init,
    headers: { "Content-Type": "application/json", ...(init.headers || {}) },
  });
  if (response.status === 204) return undefined as T;
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const err = body?.error ?? {};
    const detail = err.details?.errors?.[0];
    const message = detail ? `${detail.field}: ${detail.message}` : err.message || response.statusText;
    throw new ApiError(response.status, err.code || "HTTP_ERROR", message);
  }
  return body as T;
}

export interface ProfileInput {
  city: string;
  address_line: string;
  diet: string;
  allergens: string[];
  default_budget: number | null;
}

export const api = {
  meta: () => request<Meta>("/api/meta"),
  me: () => request<User>("/api/auth/me"),
  login: (email: string, password: string) =>
    request<User>("/api/auth/login", { method: "POST", body: JSON.stringify({ email, password }) }),
  register: (data: ProfileInput & { email: string; password: string; display_name: string }) =>
    request<User>("/api/auth/register", { method: "POST", body: JSON.stringify(data) }),
  logout: () => request<void>("/api/auth/logout", { method: "POST" }),
  updateProfile: (data: ProfileInput) => request<User>("/api/profile", { method: "PUT", body: JSON.stringify(data) }),

  cart: () => request<Cart>("/api/cart"),
  editCart: (body: Record<string, unknown>) =>
    request<CartMutation>("/api/cart/edit", { method: "POST", body: JSON.stringify(body) }),
  declineApproval: (id: string) => request<void>(`/api/approvals/${id}/decline`, { method: "POST" }),

  orders: () => request<{ orders: Order[] }>("/api/orders"),
  cancelOrder: (id: string) => request<Order>(`/api/orders/${id}/cancel`, { method: "POST" }),

  tokens: () => request<PersonalToken[]>("/api/tokens"),
  createToken: (label: string) =>
    request<PersonalToken>("/api/tokens", { method: "POST", body: JSON.stringify({ label }) }),
  revokeToken: (id: string) => request<void>(`/api/tokens/${id}`, { method: "DELETE" }),

  suggestions: () => request<string[]>("/api/suggestions"),
  conversations: () => request<{ id: string; title: string; updated_at: string }[]>("/api/conversations"),
  conversation: (id: string) =>
    request<{
      id: string;
      title: string;
      pending: string | null;
      pending_id: string | null;
      quick_replies: string[];
      context: ChatContext;
      messages: { role: "user" | "assistant"; text: string; cards: never[]; trace: never[]; usage: never }[];
    }>(`/api/conversations/${id}`),

  transcribe: async (audio: Blob): Promise<{ text: string; duration_ms: number }> => {
    const form = new FormData();
    form.append("file", audio, "speech.webm");
    const response = await fetch("/api/voice/transcribe", { method: "POST", body: form, credentials: "same-origin" });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new ApiError(response.status, body?.error?.code ?? "HTTP_ERROR", body?.error?.message ?? "Transcription failed");
    return body;
  },
};

export const rupees = (value: number | null | undefined) =>
  value === null || value === undefined ? "–" : `₹${value.toLocaleString("en-IN")}`;
