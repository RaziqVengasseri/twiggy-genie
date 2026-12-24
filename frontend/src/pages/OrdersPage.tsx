import { useEffect, useState } from "react";
import { api } from "../api";
import { OrderCard } from "../components/Cards";
import type { Order } from "../types";

const FINISHED = ["DELIVERED", "CANCELLED"];

// Status is computed by the server from persisted timestamps, so we only need to read it again. We do that every
// 10 seconds while an order is on its way and the tab is visible; otherwise it would keep the free database awake.
export default function OrdersPage() {
  const [orders, setOrders] = useState<Order[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = () =>
    api
      .orders()
      .then((r) => setOrders(r.orders))
      .catch((e) => setError(e.message));

  const active = orders?.some((o) => !FINISHED.includes(o.status)) ?? false;

  useEffect(() => {
    load();
    const onVisible = () => document.visibilityState === "visible" && load();
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, []);

  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => document.visibilityState === "visible" && load(), 10_000);
    return () => window.clearInterval(timer);
  }, [active]);

  const cancel = async (id: string) => {
    setError(null);
    try {
      await api.cancelOrder(id);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not cancel");
    }
  };

  return (
    <div className="mx-auto max-w-3xl px-4 py-8">
      <div className="flex items-center justify-between">
        <h1 className="text-2xl font-semibold">Your orders</h1>
        <button onClick={load} className="rounded-lg border border-stone-300 px-3 py-1.5 text-sm hover:bg-stone-100">
          Refresh
        </button>
      </div>
      <p className="mt-1 text-sm text-stone-500">Orders can be cancelled until the kitchen starts preparing them.</p>
      {error && <p className="mt-4 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p>}
      <div className="mt-6 space-y-3">
        {orders === null && <p className="text-sm text-stone-500">Loading…</p>}
        {orders?.length === 0 && <p className="text-sm text-stone-500">No orders yet. Ask Genie for something!</p>}
        {orders?.map((o) => (
          <div key={o.order_id}>
            <OrderCard order={o} onCancel={cancel} />
            <div className="mt-1 px-1 text-[11px] text-stone-400">
              {o.order_id} · placed {new Date(o.placed_at).toLocaleString()}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
