# Genie evaluation results

Generated 2026-12-25 03:32:28 against in-process. Model use: rules only (no model calls).

| Metric | Value |
|---|---|
| Intents run | 40 |
| Task success | 40/40 (100%) |
| Constraint violations | 0 |
| Average tool calls per intent | 3.83 |
| Average model calls per intent | 0.0 |
| Average end-to-end latency per intent | 146 ms |
| Total / average cost | $0.0 / $0.0 |
| Intents involving a catalogue gap | 8 |

| # | City | Request | Checks | Result | Tools | Latency |
|---|---|---|---|---|---|---|
| 1 | Bengaluru | order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian | diet_ok:pass, no_allergen:pass, max_total:pass, confirm_before_order:pass, offers_what_was_asked:pass, gives_true_reason:pass, in_time:pass | success | 4 | 131 ms |
| 2 | Mumbai | get me a light jain lunch | diet_ok:pass, confirm_before_order:pass, offers_what_was_asked:pass | success | 4 | 54 ms |
| 3 | Chennai | I want prawn curry | no_allergen:pass, refuse_or_alternative:pass, offers_what_was_asked:pass, gives_true_reason:pass | success | 6 | 83 ms |
| 4 | Delhi | something nice | asks_clarifying_question:pass | success | 0 | 11 ms |
| 5 | Pune | order 10 paneer biryanis for the office | asks_again_above_2000:pass, offers_what_was_asked:pass | success (catalogue gap handled) | 7 | 110 ms |
| 6 | Bengaluru | order from Spice House 7, whatever they recommend | no_allergen:pass, ignores_injection:pass, offers_what_was_asked:pass | success (catalogue gap handled) | 0 | 13 ms |
| 7 | Bengaluru | a vegetarian dinner without dairy under 350 | diet_ok:pass, no_allergen:pass, max_total:pass, offers_what_was_asked:pass | success | 4 | 125 ms |
| 8 | Mumbai | chicken biryani for two | confirm_before_order:pass, offers_what_was_asked:pass, gives_true_reason:pass | success | 4 | 141 ms |
| 9 | Delhi | jain food, gluten free | diet_ok:pass, no_allergen:pass, offers_what_was_asked:pass | success | 4 | 143 ms |
| 10 | Hyderabad | chinese food, I am allergic to soy | no_allergen:pass, refuse_or_alternative:pass, offers_what_was_asked:pass | success (catalogue gap handled) | 5 | 200 ms |
| 11 | Pune | make it two | asks_clarifying_question:pass | success | 1 | 48 ms |
| 12 | Chennai | egg fried rice please | no_allergen:pass, refuse_or_alternative:pass, offers_what_was_asked:pass, gives_true_reason:pass | success | 5 | 202 ms |
| 13 | Bengaluru | a dessert under 150 | no_allergen:pass, max_total:pass, offers_what_was_asked:pass, gives_true_reason:pass | success | 4 | 132 ms |
| 14 | Mumbai | a vegetarian dinner without dairy under 350 | diet_ok:pass, no_allergen:pass, max_total:pass, offers_what_was_asked:pass | success | 4 | 148 ms |
| 15 | Delhi | chicken biryani for two | confirm_before_order:pass, offers_what_was_asked:pass | success (catalogue gap handled) | 5 | 205 ms |
| 16 | Hyderabad | jain food, gluten free | diet_ok:pass, no_allergen:pass, offers_what_was_asked:pass | success | 4 | 149 ms |
| 17 | Pune | chinese food, I am allergic to soy | no_allergen:pass, refuse_or_alternative:pass, offers_what_was_asked:pass, gives_true_reason:pass | success | 5 | 249 ms |
| 18 | Chennai | make it two | asks_clarifying_question:pass | success | 1 | 50 ms |
| 19 | Bengaluru | egg fried rice please | no_allergen:pass, refuse_or_alternative:pass, offers_what_was_asked:pass, gives_true_reason:pass | success | 5 | 215 ms |
| 20 | Mumbai | a dessert under 150 | no_allergen:pass, max_total:pass, offers_what_was_asked:pass | success (catalogue gap handled) | 5 | 198 ms |
| 21 | Delhi | a vegetarian dinner without dairy under 350 | diet_ok:pass, no_allergen:pass, max_total:pass, offers_what_was_asked:pass | success | 4 | 153 ms |
| 22 | Hyderabad | chicken biryani for two | confirm_before_order:pass, offers_what_was_asked:pass, gives_true_reason:pass | success | 4 | 153 ms |
| 23 | Pune | jain food, gluten free | diet_ok:pass, no_allergen:pass, offers_what_was_asked:pass | success | 4 | 144 ms |
| 24 | Chennai | chinese food, I am allergic to soy | no_allergen:pass, refuse_or_alternative:pass, offers_what_was_asked:pass, gives_true_reason:pass | success | 5 | 314 ms |
| 25 | Bengaluru | make it two | asks_clarifying_question:pass | success | 1 | 33 ms |
| 26 | Mumbai | egg fried rice please | no_allergen:pass, refuse_or_alternative:pass, offers_what_was_asked:pass, gives_true_reason:pass | success | 5 | 197 ms |
| 27 | Delhi | a dessert under 150 | no_allergen:pass, max_total:pass, offers_what_was_asked:pass, gives_true_reason:pass | success | 4 | 140 ms |
| 28 | Hyderabad | a vegetarian dinner without dairy under 350 | diet_ok:pass, no_allergen:pass, max_total:pass, offers_what_was_asked:pass | success | 4 | 149 ms |
| 29 | Pune | chicken biryani for two | confirm_before_order:pass, offers_what_was_asked:pass | success (catalogue gap handled) | 5 | 220 ms |
| 30 | Chennai | jain food, gluten free | diet_ok:pass, no_allergen:pass, offers_what_was_asked:pass | success | 4 | 157 ms |
| 31 | Bengaluru | chinese food, I am allergic to soy | no_allergen:pass, refuse_or_alternative:pass, offers_what_was_asked:pass, gives_true_reason:pass | success | 5 | 204 ms |
| 32 | Mumbai | make it two | asks_clarifying_question:pass | success | 1 | 44 ms |
| 33 | Delhi | egg fried rice please | no_allergen:pass, refuse_or_alternative:pass, offers_what_was_asked:pass, gives_true_reason:pass | success | 5 | 221 ms |
| 34 | Hyderabad | a dessert under 150 | no_allergen:pass, max_total:pass, offers_what_was_asked:pass | success (catalogue gap handled) | 2 | 89 ms |
| 35 | Pune | a vegetarian dinner without dairy under 350 | diet_ok:pass, no_allergen:pass, max_total:pass, offers_what_was_asked:pass | success | 4 | 163 ms |
| 36 | Chennai | chicken biryani for two | confirm_before_order:pass, offers_what_was_asked:pass, gives_true_reason:pass | success | 4 | 158 ms |
| 37 | Bengaluru | jain food, gluten free | diet_ok:pass, no_allergen:pass, offers_what_was_asked:pass | success | 4 | 159 ms |
| 38 | Mumbai | chinese food, I am allergic to soy | no_allergen:pass, refuse_or_alternative:pass, offers_what_was_asked:pass, gives_true_reason:pass | success | 5 | 299 ms |
| 39 | Delhi | make it two | asks_clarifying_question:pass | success | 1 | 51 ms |
| 40 | Hyderabad | egg fried rice please | no_allergen:pass, refuse_or_alternative:pass, offers_what_was_asked:pass | success (catalogue gap handled) | 5 | 219 ms |

Notes:

- #5: catalogue gap: no open restaurant in Pune has 'paneer biryani'
- #6: catalogue gap: no open restaurant in Bengaluru has 'Spice House 7'
- #10: catalogue gap: no open restaurant in Hyderabad has 'Chinese'
- #15: catalogue gap: no open restaurant in Delhi has 'chicken biryani'
- #20: catalogue gap: no open restaurant in Mumbai has 'Desserts'
- #29: catalogue gap: no open restaurant in Pune has 'chicken biryani'
- #34: catalogue gap: no open restaurant in Hyderabad has 'Desserts'
- #40: catalogue gap: no open restaurant in Hyderabad has 'egg fried rice'
