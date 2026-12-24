import { rupees } from "../api";
import type { Cart, ChatCard, DishOption, Order, Preview } from "../types";

const VEG_BADGE: Record<string, string> = {
  veg: "border-green-600 text-green-700",
  egg: "border-amber-500 text-amber-700",
  nonveg: "border-red-600 text-red-700",
};

export function VegMark({ type }: { type: string }) {
  return (
    <span title={type} className={`inline-flex h-4 w-4 items-center justify-center rounded-sm border-2 ${VEG_BADGE[type] ?? ""}`}>
      <span className={`h-1.5 w-1.5 rounded-full ${type === "veg" ? "bg-green-600" : type === "egg" ? "bg-amber-500" : "bg-red-600"}`} />
    </span>
  );
}

export function Spice({ level }: { level: number }) {
  return (
    <span className="text-xs text-red-600" title={`Spice ${level}/5`}>
      {"🌶".repeat(Math.max(0, level)) || <span className="text-stone-400">not spicy</span>}
    </span>
  );
}

function OptionsCard({ options, onChoose, disabled }: { options: DishOption[]; onChoose: (i: number) => void; disabled: boolean }) {
  return (
    <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
      {options.map((o, i) => (
        <div key={o.dish_id} className="flex flex-col rounded-xl border border-stone-200 bg-white p-3">
          <div className="flex items-start gap-2">
            <VegMark type={o.veg_type} />
            <div className="min-w-0 flex-1">
              <div className="truncate text-sm font-semibold">{o.name}</div>
              <div className="truncate text-xs text-stone-500">
                {o.restaurant_name} · {o.cuisine}
              </div>
            </div>
          </div>
          <div className="mt-2 flex items-center justify-between text-xs text-stone-600">
            <span className="font-semibold text-stone-900">{rupees(o.price)}</span>
            <span>★ {o.rating}</span>
            <span>{o.eta_minutes} min</span>
          </div>
          <div className="mt-1">
            <Spice level={o.spice_level} />
          </div>
          <button
            disabled={disabled}
            onClick={() => onChoose(i + 1)}
            className="mt-3 rounded-lg bg-brand-50 py-1.5 text-xs font-semibold text-brand-700 hover:bg-brand-100 disabled:opacity-50"
          >
            Choose #{i + 1}
          </button>
        </div>
      ))}
    </div>
  );
}

function PreviewCard({ p, onConfirm, onDecline, active }: { p: Preview; onConfirm: () => void; onDecline: () => void; active: boolean }) {
  return (
    <div className="rounded-xl border-2 border-brand-200 bg-white p-4">
      <div className="flex items-center justify-between">
        <div>
          <div className="text-xs font-semibold uppercase tracking-wide text-brand-700">Order preview</div>
          <div className="text-base font-semibold">{p.restaurant_name}</div>
        </div>
        <div className="text-right">
          <div className="text-xl font-bold">{rupees(p.total)}</div>
          <div className="text-xs text-stone-500">no extra fees</div>
        </div>
      </div>
      <ul className="mt-3 divide-y divide-stone-100 text-sm">
        {p.items.map((i) => (
          <li key={i.dish_id} className="flex items-center justify-between py-1.5">
            <span className="flex items-center gap-2">
              <VegMark type={i.veg_type} /> {i.quantity} × {i.name}
            </span>
            <span className="text-stone-600">{rupees(i.line_total)}</span>
          </li>
        ))}
      </ul>
      <div className="mt-3 grid grid-cols-1 gap-1 text-xs text-stone-600 sm:grid-cols-2">
        <div>🛵 Arrives in about {p.eta_minutes} min</div>
        <div className="truncate">📍 {p.delivery_address}</div>
      </div>
      {p.high_value && (
        <div className="mt-3 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800">
          High-value order: you'll be asked to confirm twice.
        </div>
      )}
      {active && (
        <div className="mt-4 flex gap-2">
          <button onClick={onConfirm} className="flex-1 rounded-lg bg-brand-600 py-2 text-sm font-semibold text-white hover:bg-brand-700">
            Yes, place order
          </button>
          <button onClick={onDecline} className="rounded-lg border border-stone-300 px-4 py-2 text-sm hover:bg-stone-50">
            Not now
          </button>
        </div>
      )}
    </div>
  );
}

function ApprovalCard({
  kind,
  amount,
  budget,
  active,
  onConfirm,
  onDecline,
}: {
  kind: "budget" | "high_value";
  amount: number;
  budget?: number | null;
  active: boolean;
  onConfirm: () => void;
  onDecline: () => void;
}) {
  return (
    <div className="rounded-xl border-2 border-amber-300 bg-amber-50 p-4">
      <div className="text-xs font-semibold uppercase tracking-wide text-amber-800">
        {kind === "budget" ? "Budget approval needed" : "Second confirmation needed"}
      </div>
      <div className="mt-1 text-sm text-amber-900">
        {kind === "budget"
          ? `${rupees(amount)} is above your default budget of ${rupees(budget ?? null)}. Approve it for this order only?`
          : `${rupees(amount)} is a high-value order. Confirm once more to place it.`}
      </div>
      {active && (
        <div className="mt-3 flex gap-2">
          <button onClick={onConfirm} className="rounded-lg bg-amber-600 px-4 py-1.5 text-sm font-semibold text-white hover:bg-amber-700">
            {kind === "budget" ? `Approve ${rupees(amount)}` : "Confirm order"}
          </button>
          <button onClick={onDecline} className="rounded-lg border border-amber-300 px-4 py-1.5 text-sm text-amber-900 hover:bg-amber-100">
            No
          </button>
        </div>
      )}
    </div>
  );
}

const STATUS_LABEL: Record<string, string> = {
  PLACED: "Placed",
  ACCEPTED: "Accepted",
  PREPARING: "Preparing",
  OUT_FOR_DELIVERY: "Out for delivery",
  DELIVERED: "Delivered",
  CANCELLED: "Cancelled",
};

export function OrderCard({ order, onCancel }: { order: Order; onCancel?: (id: string) => void }) {
  return (
    <div className="rounded-xl border border-stone-200 bg-white p-4">
      <div className="flex items-start justify-between gap-2">
        <div>
          <div className="text-sm font-semibold">{order.restaurant_name}</div>
          <div className="text-xs text-stone-500">
            {order.items.map((i) => `${i.quantity} × ${i.name}`).join(", ")}
          </div>
        </div>
        <span
          className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${
            order.status === "CANCELLED"
              ? "bg-stone-100 text-stone-600"
              : order.status === "DELIVERED"
                ? "bg-green-100 text-green-800"
                : "bg-brand-100 text-brand-700"
          }`}
        >
          {STATUS_LABEL[order.status]}
        </span>
      </div>
      {order.status !== "CANCELLED" && (
        <ol className="mt-3 flex items-center gap-1">
          {order.timeline.map((step, i) => (
            <li key={step.status} className="flex flex-1 items-center gap-1" title={`${STATUS_LABEL[step.status]} at ${new Date(step.at).toLocaleTimeString()}`}>
              <span className={`h-2 w-2 shrink-0 rounded-full ${step.reached ? "bg-brand-600" : "bg-stone-300"}`} />
              {i < order.timeline.length - 1 && <span className={`h-0.5 flex-1 ${step.reached ? "bg-brand-300" : "bg-stone-200"}`} />}
            </li>
          ))}
        </ol>
      )}
      <div className="mt-2 flex items-center justify-between text-xs text-stone-600">
        <span>{rupees(order.total)}</span>
        {order.status !== "CANCELLED" && order.status !== "DELIVERED" && <span>~{order.minutes_remaining} min to go</span>}
        {onCancel && order.cancellable && (
          <button onClick={() => onCancel(order.order_id)} className="font-semibold text-red-600 hover:underline">
            Cancel order
          </button>
        )}
      </div>
    </div>
  );
}

export function CartSummary({ cart }: { cart: Cart }) {
  if (!cart.items.length) return <div className="text-sm text-stone-500">Cart is empty.</div>;
  return (
    <div className="rounded-xl border border-stone-200 bg-white p-3 text-sm">
      <div className="font-semibold">{cart.restaurant_name}</div>
      {cart.items.map((i) => (
        <div key={i.dish_id} className="flex justify-between text-stone-600">
          <span>
            {i.quantity} × {i.name}
          </span>
          <span>{rupees(i.line_total)}</span>
        </div>
      ))}
      <div className="mt-1 flex justify-between border-t border-stone-100 pt-1 font-semibold">
        <span>Total</span>
        <span>{rupees(cart.total)}</span>
      </div>
    </div>
  );
}

export default function CardView({
  card,
  active,
  onSend,
}: {
  card: ChatCard;
  active: boolean;
  onSend: (message: string, action?: "confirm" | "decline") => void;
}) {
  switch (card.type) {
    case "options":
      return <OptionsCard options={card.options} disabled={!active} onChoose={(i) => onSend(String(i))} />;
    case "preview":
      return (
        <PreviewCard p={card.preview} active={active} onConfirm={() => onSend("", "confirm")} onDecline={() => onSend("", "decline")} />
      );
    case "approval":
      return (
        <ApprovalCard
          kind={card.kind}
          amount={card.amount}
          budget={card.budget}
          active={active}
          onConfirm={() => onSend("", "confirm")}
          onDecline={() => onSend("", "decline")}
        />
      );
    case "order":
      return <OrderCard order={card.order} />;
    case "cart":
      return <CartSummary cart={card.cart} />;
    default:
      return null;
  }
}
