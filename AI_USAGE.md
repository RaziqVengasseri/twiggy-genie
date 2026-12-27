# AI usage log

The brief allows any AI tool, provided the author understands every line. This log records honestly how AI was
used, so the walkthrough can address it directly.

## Tools

| Tool | Used for |
|---|---|
| Claude Code (Anthropic's coding agent, models Claude Opus 5.5 and, from 24 December, Claude Opus 5.6) | Requirements analysis, approach comparison, architecture discussion, then implementation of the confirmed design: backend, MCP server, agent, frontend, tests, eval runner and documentation |
| OpenAI Codex | Architecture proposal, stack comparison, AI design review and additional offline acceptance scenarios. The review documented open gaps without changing the ordering workflow. |
| A second AI model as an independent judge, run by the author on 25 December and again on 26 December | Round 1: 90 new conversations with Genie, each scored from 1 to 5 with a reason. Round 2: the same 90, 48 new ones, and 37 situations with two chats, old previews or broken connections. It changed no code. All its findings were then fixed with Claude Code, and its conversations became permanent tests (`backend/evals/judged.json`) |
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
   - 3,456 pytest tests, on SQLite and on real Postgres 18 (after the very last addition: all of them on SQLite, and on Postgres the new
     ones and those about safety, double messages, order rules, the API and MCP);
   - a live uvicorn server called with the official MCP client over real HTTP, and with MCP Inspector (command line and web page);
   - the app connected to the real Neon database, with every restaurant and dish compared with the supplied files;
   - a browser run (login → order → confirm → track);
   - the 40 supplied requests, and 130 multi-turn conversations with helpful, failing and hostile pretend models;
   - the 160 conversations of the independent AI judge, 538 single questions, 504 changes to a cart, and thousands of generated orders and
     conversations whose right result is known before they are played;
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
- **An independent AI judge failed 15 of 90 conversations, although 1,271 AI-written tests passed.** "Shall I place it?" was answered with
  "OK 👎", and the order was placed: the AI-written code dropped every character it did not know. Now an unknown sign makes an answer
  unclear (`LEARNING_NOTES.md`, C6, story 20).
- The replay of all 90 conversations then showed that one fix had broken a conversation that was right before. A fix needs all the old
  tests again, not only the failed one.
- Some AI-written tests had protected a mistake: they expected that "less than ₹272" accepts ₹272. Every changed expectation was read
  one by one.
- The AI-written script for random conversations had an exception for the word "it". Exactly there, "remove it" removed the wrong dish.
- A limit in a sentence of its own after a question ("how much for two? Under 300 please") was forgotten. It stood in our documents as a
  known limit. Reading that list again before the deployment showed that it is a mistake, not a limit.
- **The judge came back and found seven critical mistakes, although 1,447 AI-written tests passed.** "No peanuts" was kept in the memory of
  one chat, so a second chat ordered the peanut dish. One "yes", sent twice, was taken as the answer to two questions. The AI-written
  evaluation played one chat at a time and could not see it. Now the rules of an order live with the cart, and every message and every
  answer is counted once (`LEARNING_NOTES.md`, C6, stories 27 and 28).
- One of these fixes was wrong at first, and all tests were green: "idli, ETA under 30 minutes" got "No open restaurant near you has eta".
  The generated sentences showed it (story 30).
- **One harmless sentence could stop the whole server for minutes**, because an AI-written regular expression had a repeat inside a repeat.
  No review and no judge had seen it; a test run that did not end showed it. Now a test attacks every pattern (story 31).
- The parser bugs and an ORM relationship mistake are listed in `LEARNING_NOTES.md` (section C9).

## What still needs the author

- Read and understand every file before submitting (start with `LEARNING_NOTES.md` → "Recommended reading order").
- Try the live site once by hand, with the microphone, and submit. (The migration on Neon and the deployment on Vercel were done by the author
  on 27 December. The passwords and keys were typed in by the author.)
