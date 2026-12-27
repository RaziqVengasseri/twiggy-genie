# Made-up orders with a known meaning

Generated 2026-12-27 09:11:42 by `python -m evals.made_up_orders --seed 1`. No model is used.

**Reading:** 24,000 sentences.

| Part of the order | Sentences with it | Read wrongly |
|---|---|---|
| Spending limit | 7,208 | 0 |
| Delivery time | 7,190 | 0 |
| Allergy | 7,203 | 0 |
| Diet | 7,194 | 0 |
| Spice level | 7,141 | 0 |
| Number of portions | 14,841 | 0 |
| Dish | 20,362 | 0 |
| It is a request for food | 24,000 | 0 |

**Chat:** 1,000 orders sent to the real chat, by people with different cities, diets, allergies and budgets.

| Result | Chats |
|---|---|
| a list to choose from | 645 |
| a dish in the cart | 226 |
| a question | 129 |

- Broken rules (diet, allergy, city, closed restaurant, limit, order without a yes): **0**
- Safe, but not what was asked, and not explained: **0**

No mistake is left in this run.
