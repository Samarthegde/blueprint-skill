# Research guide

Use this when you are not sure and the repo does not settle it. The goal is that the user finds
the answer and learns how to find the next one.

Show the guide in chat, one per question, and never more than 3 at a time. Say plainly what you
do not know.

## Format

> **R1: <the question, answerable with a fact>**
>
> **Why it matters:** which decision depends on it, and what changes with each answer.
>
> **What I know:** what you have confirmed, and what you only suspect. Label the difference.
>
> **Where to look:** 2 or 3 places, best first. Official documentation, then source code or
> release notes, then a small experiment. Say what to search for on the page.
>
> **How to judge it:** what a trustworthy answer looks like, and what to ignore (old versions,
> undated posts, AI summaries without a source).
>
> **Bring back:** the exact thing needed, such as a number, a quote with its link, or a
> command's output.
>
> **Time limit:** when to stop and come back with whatever they have.

Only give a link you have opened in this session. Otherwise name the site and the search words.

## Example

> **R1: How many emails a day can we send on our current email plan?**
>
> **Why it matters:** if it is above about 2,000 we can send reminders directly. If it is below,
> we need a queue, which is roughly a day more work.
>
> **What I know:** `src/mail.ts` uses the provider's API. I suspect there is a daily limit, but I
> have not confirmed the number for your plan.
>
> **Where to look:** 1) the provider's dashboard, under plan or usage. 2) Their documentation:
> search for "sending limits".
>
> **How to judge it:** trust the dashboard over the documentation, because it shows your plan.
> Ignore blog posts.
>
> **Bring back:** the daily limit and how many you send now.
>
> **Time limit:** 15 minutes. If you cannot find it, tell me what you saw and we will ask their
> support.
