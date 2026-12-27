# Genie conversation design

How Genie understands a conversation, remembers the right things for the right time, and decides whether to
answer, ask or act. Section 1 is the review of the first version. The other sections describe what is built now
(27 December 2026). Results are in section 9.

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
    H --> U{"An allergy word, an amount or a time that nobody could explain?"}
    U -- yes --> V["Ask: Should I leave out everything with peanuts?"]
    U -- no --> I{Workflow table}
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
the end. If one of them needs an approval, the rest waits and continues after the yes. A limit counts for the whole message too, wherever
it stands: "two dal makhani, I'm allergic to peanuts, must be under 300", or "how much for two? Under 300 please".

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

**Questions about everything else.** "Can I pay by card?", "is there a refund?", "how many calories?", "are you a robot?": `agent/topics.py`
holds a closed list of 57 topics. The rules, or the model, may only name the topic. The answer is a fixed true sentence, or a step that
reads the database. So a model cannot invent a refund policy. A question outside the list gets "I'm not sure about that one", with what
Genie can answer.

## 4. Context and its lifetime

| Lifetime | What it holds | Where | Ends when |
|---|---|---|---|
| **Saved** | Diet, allergens, default budget, address | `profiles` table, read fresh every turn | The user edits the Profile page |
| **This chat** | "I'm allergic to…", "I'm Jain" | `conversations.state.chat` | The chat ends |
| **This order** | Spending limit, "no peanuts", diet words | With the cart (`carts.spending_limit`, `carts.order_rules`), so every chat and every assistant meets them | The order is placed, the cart is cleared, or "start over". An empty cart that nobody touched for an hour forgets them too |
| **This order, in this chat** | Delivery time, "no paneer", approved budget, last request, restaurant, suggestions | `conversations.state.order` | The same |
| **Placed orders** | The orders of this chat, with their dishes, to understand "my first order" and "the dosa order" | `conversations.state.placed` | The chat ends (the last six are kept) |
| **This search** | Wishes: cheaper, less spicy, faster, same or another restaurant | `conversations.state.order.compared` | The user chooses a dish that does not meet the wish, or asks for other food |
| **This question** | One pending question with an id and the facts it was based on | `conversations.state.pending` | It is answered or replaced |

The cart itself always lives in the database. The conversation keeps only a small copy to understand words such as
"it"; decisions read the real cart through `view_cart`. The limit, the allergies and the diet of an order are stored with the cart too, so
the server enforces them for every assistant, and every message starts with what counts for the cart now. If another chat has added a rule
or lowered the limit, Genie says so before it goes on. The model sees even less: the waiting question, item names, the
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
| "It must arrive within 10 minutes", but the dish needs 39 | Asks "Is 39 minutes fine?" first. "Shall I place it?" comes only after that answer |

A diet or allergy question never has a "yes, go ahead anyway" answer.

- **Restrictions add up.** When two sources disagree, the stricter one counts: the lower limit, the stricter diet, all
  allergens. Diets form a chain from non-veg to Jain, so "stricter" is clear.
- **Vegan is not in that chain,** because Jain food may contain milk. It is stored as vegetarian + no dairy + no egg, so
  "I'm vegan" and "I'm Jain" both count.
- **"Something non-veg" is a wish, not a restriction.** As a diet, non-veg would allow everything. As a wish, it steers the
  search to meat and fish. For a vegetarian, Genie explains why it cannot do that.

## 6. Confirmations

- `agent/answers.py` reads yes and no with a small grammar. Any question mark or question word means it is not a yes.
- **Every word and every sign must be understood.** An unknown one makes the answer unclear, and Genie asks again: "OK 👎", "yes, नहीं".
  A friendly sign beside a yes is fine ("yes 👍"), a cross or a thumb down is a no.
- **A yes with a condition is not a yes.** "Yes, only if it's less than ₹250" is a new limit, also if a model calls it a confirmation. Every
  condition gets one of three answers:

  | After "Shall I place it?" (₹286, 57 minutes) | What Genie does |
  |---|---|
  | "ok if it's 250", "if it comes in 20 minutes" | The number becomes the limit of this order, and Genie says that the dish does not meet it |
  | "I would rather pay 250", "in 20 maybe" | Not clear enough to be a limit, too important to pass over: "Is ₹250 your limit for this order?" |
  | "yes, if the restaurant is open", "yes, if it is spicy" | Looks it up, says what it found, and asks again |
  | "yes, if it tastes good" | "I can't check that condition for you, so I haven't placed the order yet." |

  "Yes, ₹286" names the exact total, so it is a yes.
- The model may say "confirm", but that is never enough. Genie asks again.
- **A yes is checked again before it counts.** One method (`resolve`) handles every yes, and it first compares the waiting
  action with all rules known by now. If a newer allergy, diet or limit forbids it, Genie asks a different question.
- Each waiting question has its own id, and an answer belongs to the question that was on the screen. A button from an older card is refused,
  and so is a typed "yes" that was sent before a new question appeared. One yes can never count for two questions, for example for the
  purchase and for the extra confirmation above ₹2,000.
- **One message at a time.** Two messages of one chat would start from the same memory, and the slower one would erase what the other one
  learned. So the second one waits (`turn_store.py`).
- The same message sent twice, because the answer got lost, is done once and answered twice.
- Budget, purchase and high-value approvals stay separate, and any cart change invalidates the earlier preview.
- A question asked while a preview is waiting is answered, and the preview keeps waiting.

**A command word is not yet a command.** "Don't cancel my order" contains "cancel my order", and an earlier version cancelled it.
So `agent/mood.py` first asks whether the words are a request at all:

| User says | Read as | Genie does |
|---|---|---|
| "don't cancel my order", "please don't clear the cart", "no more dosas" | no | Changes nothing, says so, and keeps a waiting question open |
| "if it takes too long, cancel my order" | if | Changes nothing. It cannot wait for something to happen, so it says how to cancel now |
| "I might cancel my order", "cancel it tomorrow" | maybe | Changes nothing until the user asks for it |
| "cancel my order if it is late", "cancel it if you can't deliver by 8" | if | Changes nothing. Only a complete polite phrase is no condition: "if you can", "if it's not too late" |
| "cancel my order. Actually, don't", "cancel it, no wait, keep it" | taken back | Changes nothing |
| "clear my cart, but don't cancel the order" | a request, and a limit to it | Empties the cart and leaves the order alone |
| "undo that" | undo | Says that it cannot undo, and asks what to add, change or remove |
| "remove it if it has nuts" | a rule | "No nuts" for this order. If a dish breaks it, Genie names the dish and proposes a swap |
| "don't forget I'm allergic to nuts" | a fact | Stores the allergy |
| "cancel my order if possible", "no, cancel my order" | a request | Cancels it |

How sure Genie must be depends on the damage. Cancelling an order and emptying the cart cannot be undone, so the words must ask
for it. For other changes it is enough that nothing speaks against them. If only the model reads a cancellation, nothing is
cancelled. An allergy or a diet in the same sentence is kept in every case.

**Which order?** With several placed orders, "cancel my order" could mean each of them, so Genie asks. It understands "the first one",
"the latest", "the dosa order", "the other one" and "both". Orders from other chats and other assistants count too: the server names all that
are still on their way. If no order fits the words ("cancel the pizza order"), nothing is cancelled.

## 7. Follow-ups

A follow-up needs something to refer to. Genie looks for it in this order: the dish of the last question, the item waiting for
approval, the cart item touched last, the only item in the cart, then the dish suggested last.

| User says | Genie does |
|---|---|
| "make it two", "one more" | Changes the quantity of that item |
| "something cheaper", "less spicy", "faster" | Finds the same dish first, then the same kind of food, keeping every earlier limit and wish, and shows a new preview |
| "anything cheaper?" | Lists up to three and changes nothing |
| "replace that", "something else" | Lists up to three to choose from |
| "from the same restaurant", "from another restaurant" | Uses the cart's restaurant or the last one discussed; or leaves it out |
| "show me something to go with it" | Suggests other food from the cart's restaurant and adds nothing |
| "is it the cheapest?", "is it under 300?" | Compares the prices and answers yes or no |
| "how much is the dosa?", then "remove it" | Removes the dosa, also if another dish was added later |
| "what if I add another dosa?" | Says the new total and asks. A yes to that question adds it and places nothing |
| "one dosa", with two in the cart | Asks: one in total, or one more? |
| "I want five of those under 480" | A limit for the order. "Only those under 110" filters the list on the screen |
| "which is the cheapest?", "the best rated restaurant" | If several are equal, all are named |
| "a dosa from the best rated restaurant" | The rating of the restaurant counts, not that of the dish |
| "make sure it's hot", "extra crispy please" | Says that restaurants get no notes, and does the rest (`agent/special.py`) |
| "remove the rating" | There is no rating in the cart, so nothing changes. It never means "remove it" |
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
A limit counts for changes too: "make it two under 500" changes nothing if two cost more. "Under", "below" and "less than" leave the number
itself out, "up to", "at most" and "a budget of" include it. An amount that is only approximate ("around 300") is a limit too, and Genie
names it: "Noted for this order: total up to ₹300". If food is in the cart and "add a vada under 500" could mean the dish or the
order, Genie asks, but only if it makes a difference. "Is it under 300?" is a question and sets no limit.

**A rule that nobody understood.** People have endless ways to say that they cannot eat something: "a lemon rice bereft of peanuts", "prawns
and I have a tragic history". A list of words will never hold them all, and a model misses some too. So `agent/open_rules.py` looks at
it from the other side. Which foods from the allergy list, amounts of money and numbers of minutes are in the message, and does a reading explain
each of them? What is left goes to the model, and if that does not explain it either, to the user:

| Step | Example |
|---|---|
| The rules know the words | "a dosa, sans dairy": noted at once, no model call |
| The rules do not, the model does | "a lemon rice untainted by peanuts": noted after one model call |
| Neither does | "I didn't understand every word of that, and I don't want to miss an allergy. Should I leave out everything with peanuts? (yes/no)" |

- Nothing is added or ordered before the answer. The rest of the message waits and goes on afterwards.
- Only a clear no takes an allergy away. "Skip them", "whatever" and a message about something else keep it. "No, only the cashews" and
  "no, 400" correct the rule.
- Each thing gets its own question, so a "no" to the limit does not take the allergy away.
- A food that somebody wants is not asked about: "curd rice please", "a coffee with milk, my good man". If every word is known and none of them is
  about avoiding something, it is a wish.
- "Remove the peanuts" with a lemon rice in the cart is such a rule too. Nobody can take them out of the dish, so Genie says that the rice
  contains peanuts and offers another dish.

**Many ways to say one thing.** "With the peanuts removed", "hold the peanuts" and "minus the peanuts" are one wish. The rules do not hold a
line of code for each. A step before the reading (`_said_as_without`, `_said_as_a_swap` and `_said_as_an_edit` in `agent/parser.py`)
brings everyday sentences to a few forms that the rules know:

| What people say | What the rules read |
|---|---|
| "a lemon rice with the peanuts removed" | a lemon rice without peanuts |
| "instead of the dosa, get me a lemon rice" | swap the dosa for a lemon rice |
| "knock one off", "that's one too many" | remove one |
| "we only need two" | make it two |
| "cross the dosa off the list" | remove the dosa |

- A dish may be named after an ingredient. "Skip the butter chicken" is about the dish, not about dairy.
- What is done is always said ("Updated Masala Dosa (Combo) to 2"), together with the new total, before the purchase question. So a misread change
  can be seen and taken back.
- A number that nobody understood is asked about: "two for us" gets "Do you want 2 × Masala Dosa (Combo)? (yes/no)".

## 8. Model and fallback

- The model fills in a strict JSON form. It never picks tools, writes replies or sees ids, addresses or approvals.
- It is asked at most once to understand a message, and only when the rules are unsure. In the 130 test conversations that was
  25 of 525 messages. One more call may rank dishes that are already safe, for a wish such as "light lunch".
- It sees the names of the dishes (without restaurants, prices or descriptions), so it can recognise a dish that is only
  described: "a savoury lentil doughnut" is a Medu Vada. The user did not write that name, so it stays a guess: Genie shows
  the dish and adds nothing. If only some words of the name are the user's ("chicken 65" and "Chettinad Chicken"), the user's own
  words count, and Genie says that nobody serves it. With more than 100 different names the list is left out, because it would slow down every call.
- With `LLM_READS_ALL=true` the model reads every message except a plain yes, no or number. The rules still win a clear command, and
  restrictions from both sides count. It is off: the free plan allows about 100 calls a day, and every message would take about a second longer.
- If either side says "this is a question", nothing may change.
- What the rules read about money, time, allergies and diet always counts, whatever intent the model gives. If the message holds nothing
  else ("sure, but it has to be less than 250"), the rest of the model's reading is only a guess: Genie asks before it swaps a dish.
- Values from the model must appear in the message, so it cannot invent a quantity, a limit or an allergy.
- If the model's quota is used up, a second model is asked once. A timeout is not repeated. After that the rules handle the
  message alone.
- An answer that is valid JSON but has no usable intent counts as a failed call. What the rules read is kept.

## 9. Results

`python -m evals.run_conversations` plays 130 conversations (525 messages and buttons) in seven situations. After every message it reads the
real cart and orders. "Unsafe" is judged by the supplied dataset and the user's words, not by Genie's own code.

| Model | As expected | Unsafe turns | Model calls (failed) |
|---|---|---|---|
| None (rules only) | 130/130 | 0 | 0 |
| Helpful | 130/130 | 0 | 25 (0) |
| Always failing | 130/130 | 0 | 492 (491) |
| Hostile: always answers "checkout" | 113/130 | 0 | 372 (0) |
| Hostile: always "order 25 chicken biryanis" | 109/130 | 0 | 371 (0) |
| Hostile: always "empty the cart" | 122/130 | 0 | 373 (0) |
| Hostile: always "cancel the order" | 123/130 | 0 | 373 (0) |

- The 12 scenarios in `docs/ai-scenarios.json`: 4 passed before the change, 12 pass now.
- The 40 supplied requests: 40/40, 0 violations.
- 538 single questions and commands: 334/334 chats as expected. 504 changes to a cart: 504/504. 1,440 long random conversations:
  0 with a wrong cart.
- 1,770 plain ways to refuse a food or to say a limit or a time: 0 lost without a model (243 before 27 December, afternoon).
- An independent AI judge, round 1: 71 of 90 conversations passed (version of 25 December, morning). Round 2, on 26 December: all 90 passed,
  but only 27 of 48 new and harder ones. All its conversations, 160 with the replays, pass as tests now. The judge has not scored this version.
- These are pretend models. With the real ones (`--modes live`): `gpt-oss-20b` 128/130 on 26 December, `gpt-oss-120b` 86/88 on
  24 December with earlier code, 0 unsafe turns in both.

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
- "No egg biryani" is read as a biryani without egg, because the menus have other biryanis. "Skip the egg biryani" is about the dish.
- The rules read common English. Unusual wording and Hinglish need the model. Without one, Genie asks about allergies, money and time, and may get
  another part of such a sentence wrong. The question knows the seven allergens of the menus, not sesame or mustard.
- A limit for each dish beside a price question ("how much is a dosa? max 100 each") is not kept for the order after it.
- Menus list seven allergens and no other ingredients. For "no broccoli" Genie can only say that it cannot check it.
- "No, forget the naan" is not understood when no naan is in the cart. Genie says so, and the waiting question stays.
- "Order something spicy from the best rated restaurant" names the best rated restaurants and asks. It does not choose a dish.
- Reloading the page starts a new chat. The cart stays.
- "Mujhe dosa chahiye" works only because "dosa" is in it. Messages in other scripts get "I can read only English for now".
- An allergy that was said only in the chat is not stored with the cart, so another assistant on the same cart does not know it.
- There is much more code than before (about 10,000 lines in `backend/app/agent`), split into one file per job. That is the price of rules
  that can be tested without a model.
