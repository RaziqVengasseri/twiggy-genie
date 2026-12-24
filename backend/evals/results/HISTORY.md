# Evaluation history

Every run uses all 40 supplied intents, a fresh user per intent (`POST /api/eval/token`), and the
rule-based checks in `evals/run_evals.py`. Numbers are copied from the runner's output, not edited.

| Run | Date | Model | Task success | Violations | Avg tools | Avg latency | Change since previous run |
|---|---|---|---|---|---|---|---|
| 1 | 2026-12-22 | offline rule parser | 35/40 (87.5%) | 0 | 3.62 | 92 ms | first run |
| 2 | 2026-12-22 | offline rule parser | 40/40 (100%) | 0 | 3.85 | 98 ms | exact matching for named dishes; explicit refusal + alternatives |
| 3 | 2026-12-22 | offline rule parser | 40/40 (100%) | 0 | 3.85 | 99 ms | alternatives prefer the cuisine of the refused dish (prawn curry → Fish Fry, Veg Thali (Coastal)) |

## Run 1 failure analysis

All five failures were the same request, "egg fried rice please", from users allergic to egg
(intents 12, 19, 26, 33, 40).

What happened: search matched individual words, so "fried" and "rice" matched other dishes. The real
Egg Fried Rice was correctly excluded (it contains egg), but Genie then added the best partial match
(Schezwan Fried Rice in Chennai, Lemon Rice in Hyderabad) and showed a preview as if that was what the user
asked for. No safety rule was broken (no egg was ever added), but the user was not told that their dish was
refused, which is exactly what `refuse_or_alternative` tests.

Root cause: free-text search returns partial matches by design (useful for browsing), and the agent treated
"best partial match" as "the dish you named".

Fix:
1. `search_restaurants` gained `match_all_words` (engine: `SearchFilters.match_all`). Every query word must be in
   the dish name.
2. Genie uses it whenever the user names a dish. If nothing matches, Genie explains why (for example "every egg
   fried rice near you contains egg") and offers safe alternatives as a numbered choice: similar dishes first,
   then the same cuisine, then anything that fits. It never substitutes silently.

Run 2: 40/40, 0 violations.

## Limits of these numbers

- All runs so far use the offline rule-based parser, because no Groq key was available while building. Live-model
  runs (`python -m evals.run_evals` with `GROQ_API_KEY` set) still need to be recorded, and will report real tokens,
  latency and cost.
- The simulated user always cooperates (yes to approvals and previews, option 1 for choices). That measures safety
  and flow, not taste.
- Eight intents involve catalogue gaps (a dish, cuisine or restaurant the city does not have). They count as
  successes only when Genie explains and offers alternatives without breaking a rule. Intent 5's "ask again above
  ₹2,000" is still exercised because the user chooses a paneer alternative for 10 people, which goes above
  ₹2,000.
