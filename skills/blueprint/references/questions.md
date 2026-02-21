# Questions worth asking

A menu, not a checklist. Ask one only if the repo cannot answer it and the answer would change
what gets built.

| Area | Ask | Why it matters |
|---|---|---|
| Problem | Who has this problem, and what do they do today? | A feature nobody needs is the most expensive mistake |
| Success | How will you know it worked? | Becomes the acceptance criteria |
| Scope | What is the smallest version that is useful? What can wait? | Sets the non-goals |
| Behaviour | Walk me through one real use, start to finish | Reveals missing steps |
| Edge cases | What should happen when it is empty, duplicated, very large, or done twice? | Most bugs live here |
| Failure | If a part it depends on is down, what should the user see? | Decides retries, messages and fallbacks |
| Data | What is stored, for how long, and can it be deleted? | Hard to change once real data exists |
| Access | Who may see or do this? Who must not? | Adding permissions later is risky |
| Secrets and abuse | What would someone gain by misusing it? | Decides validation and limits |
| Scale | How many users or records now, and in a year? | Stops both overbuilding and underbuilding |
| Compatibility | Does anything already depend on what we will change? | Decides whether migration is needed |
| Constraints | Is there a deadline, budget, or required technology? | Removes options early |
| Release | How do we turn it on, and how do we undo it? | A safe way back makes mistakes cheap |
| Ownership | Who fixes it when it breaks, and how will they find out? | Decides logging and alerts |

## A good question

> **If the payment provider is down, what should the buyer see?**
> This decides whether we need to store unfinished orders.
> - **Show an error and keep the cart (recommended).** Simple, and nothing is lost. The buyer has
>   to try again.
> - **Save the order and retry later.** Smoother for the buyer, but we need a background job and
>   a way to cancel.

It is specific, says why it matters, and shows what each answer costs.

## Weak questions

- "Any other requirements?" The user cannot know what they missed. Name the gap instead.
- "Should it be secure and fast?" Everyone says yes. Ask what they would trade for it.
- "Which database do you want?" with no context. Explain the choice and recommend one.
