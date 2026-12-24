import { useState } from "react";
import { api, type ProfileInput } from "../api";
import ProfileFields from "../components/ProfileFields";
import type { Meta, User } from "../types";

export default function ProfilePage({ user, meta, onSaved }: { user: User; meta: Meta | null; onSaved: (u: User) => void }) {
  const p = user.profile;
  const [value, setValue] = useState<ProfileInput>({
    city: p?.city ?? "Bengaluru",
    address_line: p?.address_line ?? "",
    diet: p?.diet ?? "veg",
    allergens: p?.allergens ?? [],
    default_budget: p?.default_budget ?? 500,
  });
  const [status, setStatus] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    setStatus(null);
    setError(null);
    try {
      onSaved(await api.updateProfile(value));
      setStatus("Saved. Any open order preview was invalidated, because previews are bound to your address and rules.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save");
    }
  };

  return (
    <div className="mx-auto max-w-2xl px-4 py-8">
      <h1 className="text-2xl font-semibold">Your profile</h1>
      <p className="mt-1 text-sm text-stone-500">
        Genie and every connected assistant must follow these rules. The server enforces them on every cart change.
      </p>
      <form onSubmit={save} className="mt-6 rounded-2xl border border-stone-200 bg-white p-6">
        <ProfileFields value={value} onChange={setValue} meta={meta} />
        {p?.unverifiable_allergens.length ? (
          <p className="mt-4 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800">
            Twiggy's menu data does not track: {p.unverifiable_allergens.join(", ")}. Please check those with the restaurant.
          </p>
        ) : null}
        {status && <p className="mt-4 rounded-lg bg-green-50 px-3 py-2 text-sm text-green-700">{status}</p>}
        {error && <p className="mt-4 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p>}
        <button className="mt-6 rounded-lg bg-brand-600 px-5 py-2 font-semibold text-white hover:bg-brand-700">Save profile</button>
      </form>
    </div>
  );
}
