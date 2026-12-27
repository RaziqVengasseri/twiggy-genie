# Made-up orders with a known meaning

Generated 2026-12-27 18:45:05 by `python -m evals.made_up_orders --seed 1`. No model is used.

**Reading:** 24,000 sentences.

| Part of the order | Sentences with it | Read wrongly |
|---|---|---|
| Spending limit | 7,198 | 0 |
| Delivery time | 7,291 | 0 |
| Allergy | 7,167 | 0 |
| Diet | 7,217 | 0 |
| Spice level | 7,102 | 0 |
| Number of portions | 14,781 | 0 |
| Dish | 20,362 | 0 |
| It is a request for food | 24,000 | 0 |

**Chat:** 1,000 orders sent to the real chat, by people with different cities, diets, allergies and budgets.

| Result | Chats |
|---|---|
| a list to choose from | 640 |
| a dish in the cart | 223 |
| a question | 135 |
| only an answer | 2 |

- Broken rules (diet, allergy, city, closed restaurant, limit, order without a yes): **0**
- Safe, but not what was asked, and not explained: **0**

No mistake is left in this run.
