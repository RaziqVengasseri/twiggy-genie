import { useState } from "react";
import type { TraceEntry, Usage } from "../types";

// A readable trace of the MCP tool calls behind one reply. Confirmation and approval ids arrive redacted.
export default function ToolTrace({ trace, usage, live }: { trace: TraceEntry[]; usage?: Usage | null; live?: boolean }) {
  const [open, setOpen] = useState(false);
  if (!trace.length && !usage) return null;
  const failed = trace.filter((t) => !t.ok).length;
  return (
    <div className="mt-2 text-xs">
      <button onClick={() => setOpen(!open)} className="flex items-center gap-1.5 text-stone-500 hover:text-stone-800" aria-expanded={open}>
        <span className={`transition ${open || live ? "rotate-90" : ""}`}>▸</span>
        <span>
          {trace.length} tool call{trace.length === 1 ? "" : "s"}
          {failed ? ` · ${failed} rejected` : ""}
          {usage ? ` · ${(usage.latency_ms / 1000).toFixed(1)}s · ${usage.llm_calls} model call${usage.llm_calls === 1 ? "" : "s"}` : ""}
        </span>
      </button>
      {(open || live) && (
        <ol className="mt-2 space-y-1.5 border-l-2 border-stone-200 pl-3">
          {trace.map((t, i) => (
            <li key={i} className="rounded-md bg-stone-50 px-2 py-1.5">
              <div className="flex items-center gap-2">
                <span className={`h-1.5 w-1.5 rounded-full ${t.ok ? "bg-green-500" : "bg-red-500"}`} />
                <code className="font-semibold text-stone-800">{t.tool}</code>
                <span className="text-stone-400">{t.latency_ms} ms</span>
              </div>
              {Object.keys(t.args).length > 0 && (
                <div className="mt-0.5 truncate font-mono text-[11px] text-stone-500">{JSON.stringify(t.args)}</div>
              )}
              <div className={`mt-0.5 ${t.ok ? "text-stone-600" : "text-red-700"}`}>{t.summary}</div>
            </li>
          ))}
          {usage && (
            <li className="text-stone-500">
              Intent: {usage.intent_source} · tokens {usage.input_tokens}/{usage.output_tokens} · cost ${usage.cost_usd.toFixed(5)}
            </li>
          )}
        </ol>
      )}
    </div>
  );
}
