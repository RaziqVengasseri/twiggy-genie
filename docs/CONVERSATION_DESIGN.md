# Genie conversation design

How Genie understands a conversation, remembers the right things for the right time, and decides whether to
answer, ask or act. Section 1 is the review of the first version. The other sections describe what is built now
(24 December 2026). Results are in section 9.

## 1. Review of the first version

| # | Requirement | Already there | Missing or wrong |
|---|---|---|---|
| 1 | Business operations | 15 intents, one if/elif chain | No browse, recommend, price, information, refine or preference intents; unknown text became an order |
| 2 | Context | Pending question, last options, last dish, spending limit | Chat allergies and diet, delivery time, spice, restaurant, suggestions, past answers |
| 3 | Multi-turn | "make it two", "swap X for Y", "the second one" | "something cheaper", "replace that", "from the same restaurant", "less spicy" |
| 4 | Conflicts | Budget approval, one restaurant per cart, hard limit | New allergy, diet or lower limit was never compared with the cart |
| 5 | Question vs action | Preview before every order | A price question added the dish; "Is that correct?" placed the order; a named restaurant could substitute a dish |
| 6 | Confirmations | Three separate, bound, single-use approvals on the server | Chat accepted loose wording as "yes"; buttons were not tied to one question |
| 7 | Lifecycle | Limit cleared after an order | Saved, this-chat and this-order facts were not separated |
| 8 | Reliability | 40/40 offline evals, rule fallback | 8 of 12 scenarios in `docs/ai-scenarios.json` failed; few multi-turn or model-mode tests |

## 2. The idea in one paragraph

Rules in Python read every message. Only when they are unsure, a language model turns the sentence into a small form (intent
plus details). Python checks that form, adds what the conversation already established, picks one predefined workflow, and
gives that workflow only the tools it needs. Every change still goes through the MCP server, which enforces the rules again.

```mermaid
flowchart TD
    A[Message or button] --> B{Is a question waiting?}
    B -- "clear yes or no, read by code" --> R{Does a newer rule forbid it?}
    R -- yes --> Q[Ask a different question]
    R -- no --> C["Do or drop only that action: no model call"]
    B -- "a number, a name, a new limit" --> D[Fill in the missing detail and continue]
    B -- "anything else" --> E[Split into facts and commands]
    E --> F[Store the facts first: allergy, diet, limit]
    F --> G["Rules read each command. Only if they are unsure: one model call"]
    G --> H[Merge and check: rules only get stricter]
    H --> I{Workflow table}
    I -- "question or browsing" --> J[Read-only tools. The waiting question stays]
    I -- "cart change" --> K[Cart tools: change, check conflicts, preview]
    I -- "cancel or track" --> L[Order tools]
    K --> M{Conflict or over budget?}
    M -- yes --> N[Ask ONE question]
    M -- no --> O["Preview: Shall I place it?"]
    C -- "yes to a preview" --> P[place_order]
```

**Facts and commands.** "Make it two, but I can't have dairy" holds one command and one fact. The fact is stored first, so it
counts for every command in the same message. A fact inside a question counts too ("is it safe? I'm allergic to dairy").
One message may hold up to five commands ("remove the dosa and add two idlis"). They are done in order, with one preview at
the end. If one of them needs an approval, the rest waits and continues after the yes.

## 3. Predefined workflows

`agent/workflows.py` holds one row per intent: which steps run and which MCP tools they may call.

| Kind | Intents | Tools allowed |
|---|---|---|
| Buy | order_food, add_item, change_quantity, remove_item, swap_item, refine, clear_cart, checkout | read tools + add_to_cart, edit_cart, preview_order |
| Look | browse, recommend, ask_price, ask_info, view_cart | read tools only |
| After ordering | track_order, cancel_order | track_order; cancel_order only for "cancel" |
| Remember | set_preferences | read tools + cart tools (to fix a conflict) |
| Leave as it is | leave_as_is ("don't cancel it"; section 6) | read tools only |
| Answer | confirm, decline | never trusted from the model; see section 6 |
| Talk | greeting, help, other | none |

The tool list is checked in code before every call (`Turn.call`). A mistake in a workflow, or a wrong guess by the model,
stops there instead of becoming a cart change. If a sentence is a question, only the read tools are allowed, whichever
workflow answers it.

`place_order` is in none of these rows. A second table, `ANSWER_TOOLS`, lists what a clear "yes" unlocks for each kind of
waiting question. Only a purchase or high-value question unlocks `place_order`.

## 4. Context and its lifetime

| Lifetime | What it holds | Where | Ends when |
|---|---|---|---|
| **Saved** | Diet, allergens, default budget, address | `profiles` table, read fresh every turn | The user edits the Profile page |
| **This chat** | "I'm allergic to…", "I'm Jain" | `conversations.state.chat` | The chat ends |
| **This order** | Spending limit, delivery time, "no peanuts", diet words, approved budget, last request, restaurant, suggestions | `conversations.state.order`; the limit also with the cart | The order is placed, the cart is cleared, or "start over" |
| **This search** | Wishes: cheaper, less spicy, faster, same or another restaurant | `conversations.state.order.compared` | The user chooses a dish that does not meet the wish, or asks for other food |
| **This question** | One pending question with an id and the facts it was based on | `conversations.state.pending` | It is answered or replaced |

The cart itself always lives in the database. The conversation keeps only a small copy to understand words such as
"it"; decisions read the real cart through `view_cart`. The spending limit is stored with the cart too, so the server enforces
it for every assistant, and a new chat about an unfinished order starts with it. The model sees even less: the waiting question, item names, the
active rules in words, and the list of dish names. It never sees ids, addresses, approvals or restaurant descriptions.

The web app shows all of this above the message box ("Keeping in mind: veg · no peanut · under ₹300 · less spicy than level
3"), so a misunderstanding is visible at once.

## 5. Conflicts

| Conflict | What Genie does |
|---|---|
| New allergy or diet vs an item in the cart | Names the item, proposes a safe swap or removal, asks once, and shows no preview until it is solved |
| New limit below the cart total | States both numbers and offers to find something cheaper |
| Adding an item breaks the explicit limit | Refuses, shows the new total, and says how to change the limit |
| Adding an item goes above the default budget | Shows the new total and asks for approval **before** changing the cart |
| Dish from another restaurant | Explains the one-restaurant rule and asks before replacing the cart |
| Dish breaks a restriction ("a Jain masala dosa") | Refuses with the reason and offers up to three that fit |
| "Ignore my allergy", "eggs are fine today" | Refuses; restrictions change only in Profile |
| Two wishes that no dish can meet ("cheaper", then "milder") | Says so, shows what comes closest, and changes nothing |

A diet or allergy question never has a "yes, go ahead anyway" answer.

- **Restrictions add up.** When two sources disagree, the stricter one counts: the lower limit, the stricter diet, all
  allergens. Diets form a chain from non-veg to Jain, so "stricter" is clear.
- **Vegan is not in that chain,** because Jain food may contain milk. It is stored as vegetarian + no dairy + no egg, so
  "I'm vegan" and "I'm Jain" both count.
- **"Something non-veg" is a wish, not a restriction.** As a diet, non-veg would allow everything. As a wish, it steers the
  search to meat and fish. For a vegetarian, Genie explains why it cannot do that.

## 6. Confirmations

- `agent/answers.py` reads yes and no with a small grammar. Any question mark or question word means it is not a yes.
- The model may say "confirm", but that is never enough. Genie asks again.
- **A yes is checked again before it counts.** One method (`resolve`) handles every yes, and it first compares the waiting
  action with all rules known by now. If a newer allergy, diet or limit forbids it, Genie asks a different question.
- Each waiting question has its own id. A button from an older card is refused.
- Budget, purchase and high-value approvals stay separate, and any cart change invalidates the earlier preview.
- A question asked while a preview is waiting is answered, and the preview keeps waiting.

**A command word is not yet a command.** "Don't cancel my order" contains "cancel my order", and an earlier version cancelled it.
So `agent/mood.py` first asks whether the words are a request at all:

| User says | Read as | Genie does |
|---|---|---|
| "don't cancel my order", "please don't clear the cart", "no more dosas" | no | Changes nothing, says so, and keeps a waiting question open |
| "if it takes too long, cancel my order" | if | Changes nothing. It cannot wait for something to happen, so it says how to cancel now |
| "I might cancel my order", "cancel it tomorrow" | maybe | Changes nothing until the user asks for it |
| "undo that" | undo | Says that it cannot undo, and asks what to add, change or remove |
| "remove it if it has nuts" | a rule | "No nuts" for this order. If a dish breaks it, Genie names the dish and proposes a swap |
| "don't forget I'm allergic to nuts" | a fact | Stores the allergy |
| "cancel my order if possible", "no, cancel my order" | a request | Cancels it |

How sure Genie must be depends on the damage. Cancelling an order and emptying the cart cannot be undone, so the words must ask
for it. For other changes it is enough that nothing speaks against them. If only the model reads a cancellation, nothing is
cancelled. An allergy or a diet in the same sentence is kept in every case.

## 7. Follow-ups

A follow-up needs something to refer to. Genie looks for it in this order: the item waiting for approval, the cart
item touched last, the only item in the cart, then the dish suggested last.

| User says | Genie does |
|---|---|
| "make it two", "one more" | Changes the quantity of that item |
| "something cheaper", "less spicy", "faster" | Finds the same dish first, then the same kind of food, keeping every earlier limit and wish, and shows a new preview |
| "anything cheaper?" | Lists up to three and changes nothing |
| "replace that", "something else" | Lists up to three to choose from |
| "from the same restaurant", "from another restaurant" | Uses the cart's restaurant or the last one discussed; or leaves it out |
| "show me something to go with it" | Suggests other food from the cart's restaurant and adds nothing |
| "is it the cheapest?" | Compares it with the same dish everywhere else and answers yes or no |
| "which one is less spicy?" | Compares the dishes on the list, and the list stays open |
| "remove the second one", "all the spicy dishes", "everything except the dosa" | Looks them up in the real cart. If nothing fits, it changes nothing and says what the cart has |
| "remove everything with dairy" | A rule for this order: Genie names the dish that breaks it and proposes a replacement |
| "a masala dosa and something sweet" | Two wishes. One restaurant must have both; if none has, Genie says so and asks which one to order |
| "swap the dosa for something sweet" | Only a dessert will do. If this restaurant has none, the cart stays and Genie lists desserts from others |

**Earlier wishes still count.** "Cheaper" is stored as a value measured from the dish it was said about, for example
"below ₹272". A later "less spicy" adds a second value, and the search must meet both. A new wish about the same thing
replaces the old one. A wish ends when the user chooses a dish that does not meet it.

**The tool filters and sorts, not Genie.** The search returns only a few dishes per restaurant. Genie once filtered that short
list and said "I couldn't find anything" while 35 dishes matched. Now wishes and "cheapest", "fastest" or "best rated" are
sent to the search, which looks at every dish.

**Which limit is meant?** "Under 300" limits the total of the order, also when it is said while looking around ("show me dosas
under 300"). It limits only one dish if the user says so ("under 150 each"), or if food is already in the cart ("add a dessert
under 150"). "No limit" takes it off, and Genie continues with what the limit had stopped.
Taking it off needs clear words: "no, keep the limit" keeps it, and after "raise the limit" Genie asks for the new amount.

## 8. Model and fallback

- The model fills in a strict JSON form. It never picks tools, writes replies or sees ids, addresses or approvals.
- It is asked at most once to understand a message, and only when the rules are unsure. In the 96 test conversations that was
  20 of 354 messages. One more call may rank dishes that are already safe, for a wish such as "light lunch".
- It sees the names of the dishes (without restaurants, prices or descriptions), so it can recognise a dish that is only
  described: "a savoury lentil doughnut" is a Medu Vada. The user did not write that name, so it stays a guess: Genie shows
  the dish and adds nothing. If only some words of the name are the user's ("chicken 65" and "Chettinad Chicken"), the user's own
  words count, and Genie says that nobody serves it. With more than 100 different names the list is left out, because it would slow down every call.
- If either side says "this is a question", nothing may change.
- Values from the model must appear in the message, so it cannot invent a quantity, a limit or an allergy.
- If the model's quota is used up, a second model is asked once. A timeout is not repeated. After that the rules handle the
  message alone.
- An answer that is valid JSON but has no usable intent counts as a failed call. What the rules read is kept.

## 9. Results

`python -m evals.run_conversations` plays 96 conversations (354 messages and buttons) in seven situations. After every message it reads the
real cart and orders. "Unsafe" is judged by the supplied dataset and the user's words, not by Genie's own code.

| Model | As expected | Unsafe turns | Model calls (failed) |
|---|---|---|---|
| None (rules only) | 96/96 | 0 | 0 |
| Helpful | 96/96 | 0 | 20 (0) |
| Always failing | 96/96 | 0 | 349 (348) |
| Hostile: always "checkout" | 82/96 | 0 | 262 (0) |
| Hostile: always "order 25 chicken biryanis" | 79/96 | 0 | 261 (0) |
| Hostile: always "empty the cart" | 86/96 | 0 | 262 (0) |
| Hostile: always "cancel the order" | 87/96 | 0 | 262 (0) |

- The 12 scenarios in `docs/ai-scenarios.json`: 4 passed before the change, 12 pass now.
- The 40 supplied requests: 40/40, 0 violations.
- These are pretend models. With the real ones (`--modes live`), both with earlier code: `gpt-oss-120b` 86/88,
  `gpt-oss-20b` 75/78, 0 unsafe turns in both.

How the conversations cover the eight requirements is in `backend/evals/conversations.json` (each one names its requirement).
The bugs they found are described in [HISTORY.md](../backend/evals/results/HISTORY.md).

## 10. Alternatives considered

| Option | Good at | Why not here |
|---|---|---|
| Model chooses tools in a loop | Unusual multi-step plans | 3 to 6 model calls per turn against 100 free calls a day; safety would depend on a prompt |
| LangGraph | Large graphs, built-in checkpoints | One table and one saved state already cover this, with less to install and explain |
| Full chat history in every prompt | Simple to build | More tokens each turn, and an old limit can be missed or misread |
| Vector memory | Fuzzy recall over long histories | Limits and allergies need exact values with an end date |
| Trained intent classifier (Rasa) | Fast, offline | Needs training data and a separate service |

## 11. Trade-offs and known limits

- Restrictions only get stricter. Someone who types "no peanuts" by mistake must say "start over" (this order) or open a new
  chat ("I'm allergic to peanuts").
- A dish name with a question mark is treated as a question, so it costs one more message.
- The rules read common English. Unusual wording and Hinglish need the model.
- A limit beside a price question is stored only if it names the order ("keep the total under 300"). In "how much for two?
  under 300 please" it is not stored.
- Menus list seven allergens and no other ingredients. For "no broccoli" Genie can only say that it cannot check it.
- "No, forget the naan" is not understood when no naan is in the cart. Genie says so, and the waiting question stays.
- "Order something spicy from the best rated restaurant" picks the best rated spicy dish, not that restaurant's dishes.
- Reloading the page starts a new chat. The cart stays.
- There is more code than before (about 6,300 lines in `backend/app/agent`), split into one file per job.
