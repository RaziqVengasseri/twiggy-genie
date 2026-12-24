import type { Meta } from "../types";
import type { ProfileInput } from "../api";

const DIET_LABELS: Record<string, string> = {
  veg: "Vegetarian",
  eggetarian: "Eggetarian",
  nonveg: "Non-vegetarian",
  jain: "Jain",
};
const FALLBACK_CITIES = ["Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune"];
const FALLBACK_ALLERGENS = ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"];

export const inputClass =
  "w-full rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm outline-none transition focus:border-brand-500 focus:ring-2 focus:ring-brand-100";

export default function ProfileFields({
  value,
  onChange,
  meta,
}: {
  value: ProfileInput;
  onChange: (next: ProfileInput) => void;
  meta: Meta | null;
}) {
  const cities = meta?.cities.map((c) => c.name) ?? FALLBACK_CITIES;
  const allergens = meta?.allergens ?? FALLBACK_ALLERGENS;
  const toggleAllergen = (a: string) =>
    onChange({
      ...value,
      allergens: value.allergens.includes(a) ? value.allergens.filter((x) => x !== a) : [...value.allergens, a],
    });

  return (
    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
      <label className="block text-sm">
        <span className="mb-1 block font-medium text-stone-700">City</span>
        <select className={inputClass} value={value.city} onChange={(e) => onChange({ ...value, city: e.target.value })}>
          {cities.map((c) => (
            <option key={c}>{c}</option>
          ))}
        </select>
      </label>
      <label className="block text-sm">
        <span className="mb-1 block font-medium text-stone-700">Diet</span>
        <select className={inputClass} value={value.diet} onChange={(e) => onChange({ ...value, diet: e.target.value })}>
          {Object.entries(DIET_LABELS).map(([id, label]) => (
            <option key={id} value={id}>
              {label}
            </option>
          ))}
        </select>
      </label>
      <label className="block text-sm sm:col-span-2">
        <span className="mb-1 block font-medium text-stone-700">Delivery address</span>
        <input
          className={inputClass}
          value={value.address_line}
          placeholder="Flat, street, area"
          onChange={(e) => onChange({ ...value, address_line: e.target.value })}
        />
        <span className="mt-1 block text-xs text-stone-500">
          Travel time is estimated from your city's centre (an approximation for this demo).
        </span>
      </label>
      <div className="text-sm sm:col-span-2">
        <span className="mb-2 block font-medium text-stone-700">Allergies</span>
        <div className="flex flex-wrap gap-2">
          {allergens.map((a) => {
            const active = value.allergens.includes(a);
            return (
              <button
                type="button"
                key={a}
                onClick={() => toggleAllergen(a)}
                className={`rounded-full border px-3 py-1 text-xs font-medium transition ${
                  active ? "border-red-300 bg-red-50 text-red-700" : "border-stone-300 bg-white text-stone-600 hover:border-stone-400"
                }`}
              >
                {active ? "✕ " : ""}
                {a.replace("_", " ")}
              </button>
            );
          })}
        </div>
      </div>
      <label className="block text-sm">
        <span className="mb-1 block font-medium text-stone-700">Default budget per order (₹)</span>
        <input
          type="number"
          min={1}
          className={inputClass}
          value={value.default_budget ?? ""}
          onChange={(e) => onChange({ ...value, default_budget: e.target.value ? Number(e.target.value) : null })}
        />
        <span className="mt-1 block text-xs text-stone-500">Genie asks before going above this.</span>
      </label>
    </div>
  );
}
