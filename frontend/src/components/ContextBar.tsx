import { rupees } from "../api";
import type { ChatContext, User } from "../types";

// Shows what Genie is keeping in mind, and for how long, so nothing is applied in secret.
const STYLES = {
  saved: { chip: "border-stone-200 bg-stone-50 text-stone-600", title: "Saved in your profile" },
  chat: { chip: "border-sky-200 bg-sky-50 text-sky-800", title: "You said this in this chat. It lasts for this chat only" },
  order: { chip: "border-brand-200 bg-brand-50 text-brand-700", title: "For this order only. It ends when the order is placed or cleared" },
  wishes: { chip: "border-violet-200 bg-violet-50 text-violet-800", title: "What you're looking for. It ends when you choose a dish that is different" },
};

export default function ContextBar({ context, user, limit }: { context: ChatContext | null; user: User; limit?: number | null }) {
  const saved = context?.saved ?? user.profile;
  if (!saved) return null;
  const labels = {
    saved: [
      saved.diet,
      ...(saved.allergens.length ? [`no ${saved.allergens.join(", ").replace("_", " ")}`] : []),
      ...(saved.default_budget ? [`budget ${rupees(saved.default_budget)}`] : []),
    ],
    chat: context?.chat ?? [],
    // A new chat has no context yet, but the limit of an unfinished order still counts.
    order: context?.order ?? (limit ? [`total up to ${rupees(limit)}`] : []),
    wishes: context?.wishes ?? [],
  };
  return (
    <div className="mb-2 flex flex-wrap items-center gap-1.5 text-xs" aria-label="What Genie keeps in mind">
      <span className="text-stone-400">Keeping in mind:</span>
      {(["saved", "chat", "order", "wishes"] as const).flatMap((life) =>
        labels[life].map((label) => (
          <span key={life + label} title={STYLES[life].title} className={`rounded-full border px-2 py-0.5 ${STYLES[life].chip}`}>
            {label}
          </span>
        )),
      )}
    </div>
  );
}
