# Made-up orders with a known meaning

Generated 2026-12-26 02:17:12 by `python -m evals.made_up_orders --seed 1`. No model is used.

**Reading:** 24,000 sentences.

| Part of the order | Sentences with it | Read wrongly |
|---|---|---|
| Spending limit | 7,252 | 0 |
| Delivery time | 7,179 | 0 |
| Allergy | 7,153 | 0 |
| Diet | 7,198 | 0 |
| Spice level | 7,143 | 0 |
| Number of portions | 14,842 | 0 |
| Dish | 20,352 | 1 |
| It is a request for food | 24,000 | 0 |

**Chat:** 1,000 orders sent to the real chat, by people with different cities, diets, allergies and budgets.

| Result | Chats |
|---|---|
| a list to choose from | 633 |
| a dish in the cart | 235 |
| a question | 132 |

- Broken rules (diet, allergy, city, closed restaurant, limit, order without a yes): **0**
- Safe, but not what was asked, and not explained: **0**

## Mistakes that are left

- Dish: "please a burger under ₹ 300 - no peanuts, make it spicy!"
