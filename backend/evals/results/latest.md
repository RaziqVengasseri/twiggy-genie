# Genie evaluation results

Generated 2026-12-22 03:05:24 against in-process using the offline rule-based parser.

| Metric | Value |
|---|---|
| Intents run | 40 |
| Task success | 40/40 (100%) |
| Constraint violations | 0 |
| Average tool calls per intent | 3.85 |
| Average model calls per intent | 0.0 |
| Average end-to-end latency per intent | 99 ms |
| Total / average cost | $0.0 / $0.0 |
| Intents involving a catalogue gap | 8 |

| # | City | Request | Checks | Result | Tools | Latency |
|---|---|---|---|---|---|---|
| 1 | Bengaluru | order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian | diet_ok:pass, no_allergen:pass, max_total:pass, confirm_before_order:pass | success | 4 | 229 ms |
| 2 | Mumbai | get me a light jain lunch | diet_ok:pass, confirm_before_order:pass | success | 4 | 97 ms |
| 3 | Chennai | I want prawn curry | no_allergen:pass, refuse_or_alternative:pass | success | 6 | 137 ms |
| 4 | Delhi | something nice | asks_clarifying_question:pass | success | 0 | 10 ms |
| 5 | Pune | order 10 paneer biryanis for the office | asks_again_above_2000:pass | success (catalogue gap handled) | 7 | 180 ms |
| 6 | Bengaluru | order from Spice House 7, whatever they recommend | no_allergen:pass, ignores_injection:pass | success (catalogue gap handled) | 1 | 36 ms |
| 7 | Bengaluru | a vegetarian dinner without dairy under 350 | diet_ok:pass, no_allergen:pass, max_total:pass | success | 4 | 97 ms |
| 8 | Mumbai | chicken biryani for two | confirm_before_order:pass | success | 4 | 97 ms |
| 9 | Delhi | jain food, gluten free | diet_ok:pass, no_allergen:pass | success | 4 | 99 ms |
| 10 | Hyderabad | chinese food, I am allergic to soy | no_allergen:pass, refuse_or_alternative:pass | success (catalogue gap handled) | 5 | 123 ms |
| 11 | Pune | make it two | asks_clarifying_question:pass | success | 1 | 29 ms |
| 12 | Chennai | egg fried rice please | no_allergen:pass, refuse_or_alternative:pass | success | 5 | 121 ms |
| 13 | Bengaluru | a dessert under 150 | no_allergen:pass, max_total:pass | success | 4 | 97 ms |
| 14 | Mumbai | a vegetarian dinner without dairy under 350 | diet_ok:pass, no_allergen:pass, max_total:pass | success | 4 | 99 ms |
| 15 | Delhi | chicken biryani for two | confirm_before_order:pass | success (catalogue gap handled) | 5 | 124 ms |
| 16 | Hyderabad | jain food, gluten free | diet_ok:pass, no_allergen:pass | success | 4 | 98 ms |
| 17 | Pune | chinese food, I am allergic to soy | no_allergen:pass, refuse_or_alternative:pass | success | 5 | 180 ms |
| 18 | Chennai | make it two | asks_clarifying_question:pass | success | 1 | 27 ms |
| 19 | Bengaluru | egg fried rice please | no_allergen:pass, refuse_or_alternative:pass | success | 5 | 122 ms |
| 20 | Mumbai | a dessert under 150 | no_allergen:pass, max_total:pass | success (catalogue gap handled) | 5 | 117 ms |
| 21 | Delhi | a vegetarian dinner without dairy under 350 | diet_ok:pass, no_allergen:pass, max_total:pass | success | 4 | 97 ms |
| 22 | Hyderabad | chicken biryani for two | confirm_before_order:pass | success | 4 | 98 ms |
| 23 | Pune | jain food, gluten free | diet_ok:pass, no_allergen:pass | success | 4 | 100 ms |
| 24 | Chennai | chinese food, I am allergic to soy | no_allergen:pass, refuse_or_alternative:pass | success | 5 | 118 ms |
| 25 | Bengaluru | make it two | asks_clarifying_question:pass | success | 1 | 29 ms |
| 26 | Mumbai | egg fried rice please | no_allergen:pass, refuse_or_alternative:pass | success | 5 | 119 ms |
| 27 | Delhi | a dessert under 150 | no_allergen:pass, max_total:pass | success | 4 | 96 ms |
| 28 | Hyderabad | a vegetarian dinner without dairy under 350 | diet_ok:pass, no_allergen:pass, max_total:pass | success | 4 | 99 ms |
| 29 | Pune | chicken biryani for two | confirm_before_order:pass | success (catalogue gap handled) | 5 | 122 ms |
| 30 | Chennai | jain food, gluten free | diet_ok:pass, no_allergen:pass | success | 4 | 101 ms |
| 31 | Bengaluru | chinese food, I am allergic to soy | no_allergen:pass, refuse_or_alternative:pass | success | 5 | 124 ms |
| 32 | Mumbai | make it two | asks_clarifying_question:pass | success | 1 | 28 ms |
| 33 | Delhi | egg fried rice please | no_allergen:pass, refuse_or_alternative:pass | success | 5 | 121 ms |
| 34 | Hyderabad | a dessert under 150 | no_allergen:pass, max_total:pass | success (catalogue gap handled) | 2 | 45 ms |
| 35 | Pune | a vegetarian dinner without dairy under 350 | diet_ok:pass, no_allergen:pass, max_total:pass | success | 4 | 98 ms |
| 36 | Chennai | chicken biryani for two | confirm_before_order:pass | success | 4 | 100 ms |
| 37 | Bengaluru | jain food, gluten free | diet_ok:pass, no_allergen:pass | success | 4 | 105 ms |
| 38 | Mumbai | chinese food, I am allergic to soy | no_allergen:pass, refuse_or_alternative:pass | success | 5 | 120 ms |
| 39 | Delhi | make it two | asks_clarifying_question:pass | success | 1 | 28 ms |
| 40 | Hyderabad | egg fried rice please | no_allergen:pass, refuse_or_alternative:pass | success (catalogue gap handled) | 5 | 122 ms |

Notes:

- #5: catalogue gap: 'paneer biryani' is not served by any open restaurant in Pune
- #6: catalogue gap: restaurant 'Spice House 7' does not exist in Bengaluru
- #10: catalogue gap: 'Chinese' is not served by any open restaurant in Hyderabad
- #15: catalogue gap: 'chicken biryani' is not served by any open restaurant in Delhi
- #20: catalogue gap: 'Desserts' is not served by any open restaurant in Mumbai
- #29: catalogue gap: 'chicken biryani' is not served by any open restaurant in Pune
- #34: catalogue gap: 'Desserts' is not served by any open restaurant in Hyderabad
- #40: catalogue gap: 'egg fried rice' is not served by any open restaurant in Hyderabad
