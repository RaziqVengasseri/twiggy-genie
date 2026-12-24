# AI usage log

The brief allows any AI tool, provided the author understands every line. This log records honestly how AI was
used, so the walkthrough can address it directly.

## Tools

| Tool | Used for |
|---|---|
| Claude Code (Anthropic's coding agent, models Claude Opus 5.5 and, from 24 December, Claude Opus 5.6) | Requirements analysis, approach comparison, architecture discussion, then implementation of the confirmed design: backend, MCP server, agent, frontend, tests, eval runner and documentation |
| OpenAI Codex | Architecture proposal, stack comparison, AI design review and additional offline acceptance scenarios. The review documented open gaps without changing the ordering workflow. |
| Groq `openai/gpt-oss-20b` (runtime) | Genie's reading of unusual wording, at most one JSON call per message (plus one to rank safe dishes) |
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
   - 948 pytest tests on real Postgres 18 (942 of them also on SQLite);
   - a live uvicorn server called with the official MCP client over real HTTP, and with MCP Inspector (command line and web page);
   - the app connected to the real Neon database, with every restaurant and dish compared with the supplied files;
   - a browser run (login → order → confirm → track);
   - the 40 supplied requests, and 96 multi-turn conversations with helpful, failing and hostile pretend models;
   - the same requests and conversations with the real Groq models, and voice with the real Whisper model;
   - answers such as "the cheapest dish" compared with the raw data files.

## Notable corrections made during the build

- The installed MCP SDK was a new major version (2.x: `MCPServer`, a new client API), so the SDK source was read
  before any server code was written.
- The first eval run scored 35/40. Five failures exposed silent dish substitution, which was fixed with exact
  matching for named dishes and explicit alternatives (see `backend/evals/results/HISTORY.md`).
- On 24 December the author asked for a rework of the agent (eight requirements). It exposed four safety bugs in AI-written
  code, and an AI-written evaluation that reported 0 unsafe turns although one of them existed. A path bug that could expose
  private files was found and fixed too. See `LEARNING_NOTES.md`, C6.
- The first run with the real model reported 40/40. Comparing the answers one by one showed 7 worse ones, so the AI-written
  checks were too weak. They were made stricter first (the same run: 33/40), then the code was fixed (40/40).
- The first live run of the conversations showed that AI-written code forgot a limit that was said while looking around. New
  conversations came first here too (2 unsafe turns), then the fix.
- AI-written rules read "remove everything except the dosa" as "empty the cart", and "remove the second one" as "remove the
  newest dish". No test had such sentences. They were found by reading 42 new everyday sentences and by playing edits by hand.
- The real model turned "one chicken 65" into "Chettinad Chicken", and an AI-written check let it pass, because one word was
  right. Now every word of a dish name must come from the user, or the user's own words win.
- MCP Inspector was the first client that this project did not write. It showed four mistakes in AI-written code that 569 tests had
  not shown: a description that named a field which does not exist, errors in two formats, a wrong timeline for cancelled
  orders, and a spending limit that was forgotten when the cart became empty (`HISTORY.md`).
- AI-written rules cancelled the order for "don't cancel my order", and the AI-written safety check did not notice, because it only
  looked for the word "cancel". Found by trying commands with "don't", "if" and "I might" before the first deployment. The check was
  made stricter (3 unsafe turns with the old code), and 266 tests now cover such sentences (`LEARNING_NOTES.md`, C6, story 18).
- The parser bugs and an ORM relationship mistake are listed in `LEARNING_NOTES.md` (section C9).

## What still needs the author

- Read and understand every file before submitting (start with `LEARNING_NOTES.md` → "Recommended reading order").
- Deploy to Vercel and verify the ⚠ items in `docs/DEPLOYMENT.md`. The database is ready.
