// How the page says diets and allergens: with the same words as Genie (backend/app/agent/policy.py).
import type { Cart } from "./types";

const DIET_WORDS: Record<string, string> = { veg: "vegetarian", jain: "Jain", eggetarian: "vegetarian or egg" };
const ALLERGEN_WORDS: Record<string, string> = { peanut: "peanuts", tree_nut: "tree nuts", egg: "eggs" };

export const listInWords = (words: string[], last = "or") => words.join(", ").replace(/, ([^,]+)$/, ` ${last} $1`);
export const dietInWords = (diet?: string | null) => (diet && DIET_WORDS[diet]) || "";
export const allergensInWords = (allergens: string[]) => listInWords(allergens.map((a) => ALLERGEN_WORDS[a] ?? a));

// What was told for this order, in any chat or app: ["vegetarian", "no dairy or eggs"].
export const orderRules = (cart: Cart | null) => {
  const { diet = null, exclude_allergens: without = [] } = cart?.order_rules ?? {};
  return [dietInWords(diet), without.length ? `no ${allergensInWords(without)}` : ""].filter(Boolean);
};
