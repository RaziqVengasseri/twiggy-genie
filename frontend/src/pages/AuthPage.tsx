import { useState } from "react";
import { api, type ProfileInput } from "../api";
import ProfileFields, { inputClass } from "../components/ProfileFields";
import type { Meta, User } from "../types";

export default function AuthPage({ meta, onAuthenticated }: { meta: Meta | null; onAuthenticated: (u: User) => void }) {
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [profile, setProfile] = useState<ProfileInput>({
    city: "Bengaluru",
    address_line: "",
    diet: "veg",
    allergens: [],
    default_budget: 500,
  });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const user =
        mode === "login"
          ? await api.login(email, password)
          : await api.register({ ...profile, email, password, display_name: name });
      onAuthenticated(user);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="min-h-full bg-gradient-to-b from-brand-50 to-stone-50">
      <div className="mx-auto grid max-w-6xl grid-cols-1 gap-10 px-4 py-10 lg:grid-cols-2 lg:py-16">
        <section className="flex flex-col justify-center">
          <span className="mb-6 flex h-12 w-12 items-center justify-center rounded-2xl bg-brand-600 text-2xl font-bold text-white">T</span>
          <h1 className="text-4xl font-bold tracking-tight text-stone-900 sm:text-5xl">
            Order food by just <span className="text-brand-600">asking.</span>
          </h1>
          <p className="mt-4 max-w-md text-lg text-stone-600">
            “Something spicy under ₹300, no peanuts, I’m vegetarian.” Genie finds it, checks your diet and allergies in
            code, shows you the order, and waits for your yes.
          </p>
          <ul className="mt-6 space-y-2 text-sm text-stone-600">
            <li>✓ Diet and allergen rules enforced by the server, not the model</li>
            <li>✓ Every order previewed and confirmed by you</li>
            <li>✓ Also works from Claude Desktop, Cursor or any MCP client</li>
          </ul>
        </section>

        <form onSubmit={submit} className="rounded-2xl border border-stone-200 bg-white p-6 shadow-sm sm:p-8">
          <div className="mb-6 flex rounded-lg bg-stone-100 p-1 text-sm font-medium">
            {(["login", "register"] as const).map((m) => (
              <button
                type="button"
                key={m}
                onClick={() => setMode(m)}
                className={`flex-1 rounded-md py-2 transition ${mode === m ? "bg-white shadow-sm" : "text-stone-500"}`}
              >
                {m === "login" ? "Log in" : "Create account"}
              </button>
            ))}
          </div>
          <div className="space-y-4">
            {mode === "register" && (
              <label className="block text-sm">
                <span className="mb-1 block font-medium text-stone-700">Name</span>
                <input className={inputClass} value={name} onChange={(e) => setName(e.target.value)} required />
              </label>
            )}
            <label className="block text-sm">
              <span className="mb-1 block font-medium text-stone-700">Email</span>
              <input
                type="email"
                autoComplete="email"
                className={inputClass}
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
              />
            </label>
            <label className="block text-sm">
              <span className="mb-1 block font-medium text-stone-700">Password</span>
              <input
                type="password"
                autoComplete={mode === "login" ? "current-password" : "new-password"}
                minLength={8}
                className={inputClass}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
              />
            </label>
            {mode === "register" && <ProfileFields value={profile} onChange={setProfile} meta={meta} />}
          </div>
          {error && <p className="mt-4 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p>}
          <button
            disabled={busy}
            className="mt-6 w-full rounded-lg bg-brand-600 py-2.5 font-semibold text-white transition hover:bg-brand-700 disabled:opacity-60"
          >
            {busy ? "Please wait…" : mode === "login" ? "Log in" : "Create account"}
          </button>
          {mode === "login" && (
            <p className="mt-4 text-center text-xs text-stone-500">
              Demo login (after running the demo seed): <code>demo@twiggy.test</code> / <code>twiggy-demo-1</code>
            </p>
          )}
        </form>
      </div>
    </div>
  );
}
