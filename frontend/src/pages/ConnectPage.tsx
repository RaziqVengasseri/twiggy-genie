import { useEffect, useState } from "react";
import { api } from "../api";
import { inputClass } from "../components/ProfileFields";
import type { Meta, PersonalToken } from "../types";

function Snippet({ title, code }: { title: string; code: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="rounded-xl border border-stone-200 bg-white">
      <div className="flex items-center justify-between border-b border-stone-100 px-4 py-2">
        <span className="text-sm font-medium">{title}</span>
        <button
          className="text-xs font-semibold text-brand-700"
          onClick={() => {
            navigator.clipboard.writeText(code).then(() => setCopied(true));
            window.setTimeout(() => setCopied(false), 1500);
          }}
        >
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre className="overflow-x-auto px-4 py-3 text-xs leading-relaxed text-stone-700">{code}</pre>
    </div>
  );
}

export default function ConnectPage({ meta }: { meta: Meta | null }) {
  const [tokens, setTokens] = useState<PersonalToken[]>([]);
  const [label, setLabel] = useState("Claude Desktop");
  const [fresh, setFresh] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const mcpUrl = meta?.mcp_url ?? `${window.location.origin}/mcp`;
  const token = fresh ?? "<YOUR_TOKEN>";

  const load = () => api.tokens().then(setTokens).catch((e) => setError(e.message));
  useEffect(() => {
    load();
  }, []);

  const create = async () => {
    setError(null);
    try {
      const created = await api.createToken(label);
      setFresh(created.token ?? null);
      load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create token");
    }
  };

  return (
    <div className="mx-auto max-w-3xl px-4 py-8">
      <h1 className="text-2xl font-semibold">Connect an assistant</h1>
      <p className="mt-1 text-sm text-stone-500">
        Order from Claude Desktop, Cursor or MCP Inspector using the same tools and rules as Genie. Each assistant gets
        its own revocable token tied to your account.
      </p>

      <div className="mt-6 rounded-2xl border border-stone-200 bg-white p-5">
        <div className="text-sm font-medium">MCP endpoint (Streamable HTTP)</div>
        <code className="mt-1 block rounded-lg bg-stone-100 px-3 py-2 text-sm">{mcpUrl}</code>
        <div className="mt-4 flex flex-col gap-2 sm:flex-row">
          <input className={inputClass} value={label} onChange={(e) => setLabel(e.target.value)} placeholder="Token name" />
          <button onClick={create} className="shrink-0 rounded-lg bg-brand-600 px-4 py-2 text-sm font-semibold text-white hover:bg-brand-700">
            Create token
          </button>
        </div>
        {fresh && (
          <div className="mt-3 rounded-lg bg-green-50 p-3 text-sm text-green-800">
            Copy this token now; it won't be shown again:
            <code className="mt-1 block break-all rounded bg-white px-2 py-1 text-xs">{fresh}</code>
          </div>
        )}
        {error && <p className="mt-3 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p>}
        <ul className="mt-4 divide-y divide-stone-100 text-sm">
          {tokens.map((t) => (
            <li key={t.id} className="flex items-center justify-between py-2">
              <div>
                <div className="font-medium">{t.label}</div>
                <div className="text-xs text-stone-500">
                  {t.revoked_at ? "Revoked" : t.last_used_at ? `Last used ${new Date(t.last_used_at).toLocaleString()}` : "Never used"}
                </div>
              </div>
              {!t.revoked_at && (
                <button onClick={() => api.revokeToken(t.id).then(load)} className="text-xs font-semibold text-red-600 hover:underline">
                  Revoke
                </button>
              )}
            </li>
          ))}
        </ul>
      </div>

      <h2 className="mt-8 text-lg font-semibold">Setup snippets</h2>
      <div className="mt-3 space-y-4">
        <Snippet
          title="Cursor (.cursor/mcp.json)"
          code={JSON.stringify({ mcpServers: { twiggy: { url: mcpUrl, headers: { Authorization: `Bearer ${token}` } } } }, null, 2)}
        />
        <Snippet
          title="Claude Desktop (claude_desktop_config.json, via mcp-remote)"
          code={JSON.stringify(
            {
              mcpServers: {
                twiggy: { command: "npx", args: ["-y", "mcp-remote", mcpUrl, "--header", `Authorization: Bearer ${token}`] },
              },
            },
            null,
            2,
          )}
        />
        <Snippet
          title="MCP Inspector (needs Node 22.19 or newer)"
          code={`npx @modelcontextprotocol/inspector@2.13.0 --web --transport http --server-url ${mcpUrl} --header "Authorization: Bearer ${token}"`}
        />
        <Snippet
          title="Evaluator token (fresh test user)"
          code={`curl -X POST ${mcpUrl.replace(/\/mcp$/, "")}/api/eval/token \\\n  -H "Content-Type: application/json" \\\n  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'`}
        />
      </div>
    </div>
  );
}
