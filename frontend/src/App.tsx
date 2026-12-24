import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import type { Meta, User } from "./types";
import AuthPage from "./pages/AuthPage";
import GeniePage from "./pages/GeniePage";
import OrdersPage from "./pages/OrdersPage";
import ProfilePage from "./pages/ProfilePage";
import ConnectPage from "./pages/ConnectPage";

type Page = "genie" | "orders" | "profile" | "connect";
const PAGES: { id: Page; label: string; short?: string }[] = [
  { id: "genie", label: "Genie" },
  { id: "orders", label: "Orders" },
  { id: "profile", label: "Profile" },
  { id: "connect", label: "Connect an assistant", short: "Connect" },
];

function pageFromHash(): Page {
  const value = window.location.hash.replace("#/", "") as Page;
  return PAGES.some((p) => p.id === value) ? value : "genie";
}

export default function App() {
  const [user, setUser] = useState<User | null>(null);
  const [meta, setMeta] = useState<Meta | null>(null);
  const [loading, setLoading] = useState(true);
  const [page, setPage] = useState<Page>(pageFromHash());

  useEffect(() => {
    api.meta().then(setMeta).catch(() => undefined);
    api
      .me()
      .then(setUser)
      .catch(() => setUser(null))
      .finally(() => setLoading(false));
    const onHash = () => setPage(pageFromHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const navigate = useCallback((next: Page) => {
    window.location.hash = `#/${next}`;
    setPage(next);
  }, []);

  const logout = async () => {
    await api.logout().catch(() => undefined);
    setUser(null);
  };

  if (loading) {
    return <div className="flex h-full items-center justify-center text-stone-500">Loading Twiggy…</div>;
  }
  if (!user) {
    return <AuthPage meta={meta} onAuthenticated={setUser} />;
  }

  return (
    <div className="flex h-full flex-col">
      <header className="sticky top-0 z-20 border-b border-stone-200 bg-white/90 backdrop-blur">
        <div className="mx-auto flex max-w-7xl items-center gap-2 px-3 py-3 sm:gap-4 sm:px-4">
          <button onClick={() => navigate("genie")} className="flex items-center gap-2" aria-label="Twiggy Genie home">
            <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-brand-600 text-lg font-bold text-white">T</span>
            <span className="hidden text-lg font-semibold tracking-tight sm:block">
              Twiggy <span className="text-brand-600">Genie</span>
            </span>
          </button>
          <nav className="flex flex-1 gap-0.5 overflow-x-auto scrollbar-none sm:gap-1">
            {PAGES.map((p) => (
              <button
                key={p.id}
                onClick={() => navigate(p.id)}
                className={`whitespace-nowrap rounded-lg px-1.5 py-1.5 text-[13px] font-medium transition sm:px-3 sm:text-sm ${
                  page === p.id ? "bg-brand-50 text-brand-700" : "text-stone-600 hover:bg-stone-100"
                }`}
              >
                <span className={p.short ? "hidden sm:inline" : ""}>{p.label}</span>
                {p.short && <span className="sm:hidden">{p.short}</span>}
              </button>
            ))}
          </nav>
          <div className="hidden text-right text-xs leading-tight text-stone-500 md:block">
            <div className="font-medium text-stone-700">{user.display_name || user.email}</div>
            <div>
              {user.profile?.city} · {user.profile?.diet}
              {user.profile?.allergens.length ? ` · no ${user.profile.allergens.join(", ")}` : ""}
            </div>
          </div>
          <button onClick={logout} className="whitespace-nowrap rounded-lg px-1.5 py-1.5 text-[13px] text-stone-600 hover:bg-stone-100 sm:px-3 sm:text-sm">
            Log out
          </button>
        </div>
      </header>
      <main className="min-h-0 flex-1">
        {page === "genie" && <GeniePage user={user} meta={meta} />}
        {page === "orders" && <OrdersPage />}
        {page === "profile" && <ProfilePage user={user} meta={meta} onSaved={setUser} />}
        {page === "connect" && <ConnectPage meta={meta} />}
      </main>
    </div>
  );
}
