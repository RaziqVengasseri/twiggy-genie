import { useState } from "react";
import { api, ApiError, rupees } from "../api";
import type { ApprovalRequest, Cart } from "../types";
import { orderRules } from "../words";
import { Spice, VegMark } from "./Cards";

// Live cart. Buttons call the same server rules as Genie and MCP (/api/cart/edit).
export default function CartPanel({
  cart,
  onCart,
  onCheckout,
  busy,
}: {
  cart: Cart | null;
  onCart: (c: Cart) => void;
  onCheckout: () => void;
  busy: boolean;
}) {
  const [error, setError] = useState<string | null>(null);
  const [approval, setApproval] = useState<{ request: ApprovalRequest; body: Record<string, unknown> } | null>(null);
  const [saving, setSaving] = useState(false);

  // `cart_version` says which cart was on the screen. If a chat has changed it since, the server refuses, and the page shows the cart as it is now.
  const edit = async (body: Record<string, unknown>) => {
    setError(null);
    setSaving(true);
    try {
      const result = await api.editCart({ cart_version: cart?.version, ...body });
      onCart(result.cart);
      setApproval(result.status === "pending_approval" && result.approval ? { request: result.approval, body } : null);
    } catch (err) {
      setApproval(null);
      const changed = err instanceof ApiError && err.code === "CART_CONFLICT";
      setError(changed ? "Your cart was changed somewhere else, so I left it alone. This is how it looks now." : err instanceof Error ? err.message : "Could not update the cart");
      if (changed) await api.cart().then(onCart).catch(() => undefined);
    } finally {
      setSaving(false);
    }
  };

  const approve = async () => {
    if (!approval) return;
    await edit({ ...approval.body, budget_approval_id: approval.request.approval_id });
  };

  if (!cart) return <aside className="p-4 text-sm text-stone-500">Loading cart…</aside>;
  const rules = orderRules(cart);

  return (
    <aside className="flex h-full flex-col">
      <div className="border-b border-stone-200 px-4 py-3">
        <h2 className="font-semibold">Your cart</h2>
        <p className="text-xs text-stone-500">{cart.restaurant_name ?? "One restaurant per cart"}</p>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3 scrollbar-thin">
        {!cart.items.length && <p className="py-8 text-center text-sm text-stone-400">Nothing here yet. Ask Genie for something tasty.</p>}
        <ul className="space-y-3">
          {cart.items.map((line) => (
            <li key={line.dish_id} className="rounded-xl border border-stone-200 bg-white p-3">
              <div className="flex items-start gap-2">
                <VegMark type={line.veg_type} />
                <div className="min-w-0 flex-1">
                  <div className="text-sm font-medium leading-tight">{line.name}</div>
                  <div className="mt-0.5 flex items-center gap-2 text-xs text-stone-500">
                    {rupees(line.unit_price)} <Spice level={line.spice_level} />
                  </div>
                  {line.allergens.length > 0 && <div className="mt-0.5 text-[11px] text-stone-400">contains {line.allergens.join(", ")}</div>}
                </div>
              </div>
              <div className="mt-2 flex items-center justify-between">
                <div className="flex items-center rounded-lg border border-stone-300">
                  <button
                    className="px-2.5 py-0.5 text-stone-600 hover:bg-stone-100 disabled:opacity-40"
                    disabled={saving}
                    aria-label={`One fewer ${line.name}`}
                    onClick={() => edit({ action: "set_quantity", dish_id: line.dish_id, quantity: line.quantity - 1 })}
                  >
                    −
                  </button>
                  <span className="w-7 text-center text-sm font-medium">{line.quantity}</span>
                  <button
                    className="px-2.5 py-0.5 text-stone-600 hover:bg-stone-100 disabled:opacity-40"
                    disabled={saving}
                    aria-label={`One more ${line.name}`}
                    onClick={() => edit({ action: "set_quantity", dish_id: line.dish_id, quantity: line.quantity + 1 })}
                  >
                    +
                  </button>
                </div>
                <span className="text-sm font-semibold">{rupees(line.line_total)}</span>
              </div>
            </li>
          ))}
        </ul>
        {approval && (
          <div className="mt-3 rounded-xl border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900">
            {rupees(approval.request.amount)} is above your default budget. Approve it for this order?
            <div className="mt-2 flex gap-2">
              <button onClick={approve} disabled={saving} className="rounded-md bg-amber-600 px-3 py-1 font-semibold text-white disabled:opacity-40">
                Approve
              </button>
              <button
                onClick={() => {
                  api.declineApproval(approval.request.approval_id).catch(() => undefined);
                  setApproval(null);
                }}
                className="rounded-md border border-amber-300 px-3 py-1"
              >
                No
              </button>
            </div>
          </div>
        )}
        {error && <p className="mt-3 rounded-lg bg-red-50 px-3 py-2 text-xs text-red-700">{error}</p>}
      </div>
      <div className="border-t border-stone-200 px-4 py-3 text-sm">
        <div className="flex justify-between">
          <span className="text-stone-500">Total</span>
          <span className="text-lg font-bold">{rupees(cart.total)}</span>
        </div>
        <div className="mt-1 space-y-0.5 text-xs text-stone-500">
          {rules.length > 0 && <div title="Told in a chat or an app. It counts until this order is placed or the cart is cleared">For this order: {rules.join(", ")}</div>}
          {cart.eta_minutes && <div>Arrives in about {cart.eta_minutes} min</div>}
          <div>
            Budget {rupees(cart.budget.default_budget)}
            {cart.budget.approved_override ? ` · approved ${rupees(cart.budget.approved_override)} for this order` : ""}
            {cart.budget.spending_limit ? ` · limit ${rupees(cart.budget.spending_limit)}` : ""}
          </div>
        </div>
        <button
          disabled={!cart.items.length || busy}
          onClick={onCheckout}
          className="mt-3 w-full rounded-lg bg-brand-600 py-2 font-semibold text-white hover:bg-brand-700 disabled:opacity-40"
        >
          Review order with Genie
        </button>
      </div>
    </aside>
  );
}
