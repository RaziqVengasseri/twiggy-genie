# AI usage log

The brief allows any AI tool, provided the author understands every line. This log records honestly how AI was
used, so the walkthrough can address it directly.

## Tools

| Tool | Used for |
|---|---|
| Claude Code (Anthropic's coding agent, model Claude Opus 5.5) | Requirements analysis, approach comparison, architecture discussion, then implementation of the confirmed design: backend, MCP server, agent, frontend, tests, eval runner and documentation |
| OpenAI Codex | Architecture proposal, stack comparison, AI design review and additional offline acceptance scenarios. The review documented open gaps without changing the ordering workflow. |
| Groq `openai/gpt-oss-20b` (runtime) | Genie's intent extraction, one JSON call per ordinary turn |
| Groq `whisper-large-v3-turbo` (runtime) | Voice transcription |

## How the work was split

1. **Human decisions (author):** the stack (Python/FastAPI, React/Vite/Tailwind, Groq, Neon/Vercel, ₹0 budget),
   the architecture (modular monolith, hybrid agent, MCP-only path for Genie) and the business rules (one
   restaurant per cart, budget approvals, separate purchase and high-value approvals, 5-minute single-use
   confirmations, cancellation before PREPARING). These were written down as "confirmed decisions" before any
   code was generated.
2. **AI implementation:** Claude Code implemented those decisions phase by phase, ran the tests after each phase
   and fixed failures. Progress was tracked in `PROGRESS.md` and explanations in `LEARNING_NOTES.md`.
3. **Verification:** behaviour was verified by running code, not by trusting generated code:
   - 60 pytest tests on SQLite and on real Postgres 18;
   - a live uvicorn server called with the official MCP client over real HTTP;
   - a browser run (login → order → confirm → track);
   - the 40-intent eval runner.

## Notable corrections made during the build

- The installed MCP SDK was a new major version (2.x: `MCPServer`, a new client API), so the SDK source was read
  before any server code was written.
- The first eval run scored 35/40. Five failures exposed silent dish substitution, which was fixed with exact
  matching for named dishes and explicit alternatives (see `backend/evals/results/HISTORY.md`).
- The parser bugs and an ORM relationship mistake are listed in `LEARNING_NOTES.md` (section C9).

## What still needs the author

- Read and understand every file before submitting (start with `LEARNING_NOTES.md` → "Recommended reading order").
- Run the live-model eval with a Groq key and record the real tokens, latency and cost.
- Deploy to Vercel and Neon and verify the ⚠ items in `docs/DEPLOYMENT.md`.
