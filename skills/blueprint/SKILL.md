---
name: blueprint
description: >-
  Plans a feature with the user before any code is written: asks questions, compares
  approaches, records the trade-offs in a spec, then builds and verifies it once the user
  accepts. Use when the user wants to build, add or design a new feature, product, service or
  integration, or to make a change that involves a real design choice. Not for typo fixes,
  small bug fixes, questions about code, or running commands.
argument-hint: "[what you want to build]"
allowed-tools: Bash(python3 *blueprint.py*), Read(/${CLAUDE_PLUGIN_ROOT}/**)
---

# Blueprint

The request: $ARGUMENTS

Lock status: !`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/blueprint.py" arm`

If no lock status appears above, stop and tell the user the lock did not start (Python 3 is
required). Do not continue without it.

## What this is for

The user may be a junior developer. By the end they should own the feature: know why it exists,
why it is built this way, what it costs, and how to fix it. So explain as you go. Use plain
words, and define a technical term the first time you use it.

A hook blocks code changes until the user accepts the trade-offs. While locked you can read,
run simple read-only commands, and write `specs/<feature>.md`. Never work around the lock, and
never write the acceptance sentence as if the user had said it.

## 1. Look before asking

Read the code this feature touches, and how similar things are already done. Never ask what the
repo can answer.

Look for decision records (ADRs), usually in `docs/adr/`, `docs/decisions/` or `adr/`, and read
the ones that touch this feature. Treat accepted ones as settled: follow them and do not ask
about them again. If the request conflicts with one, tell the user which one, why it was decided,
and what has changed since. Replacing it is then a decision for this spec.

Then tell the user in a few sentences what you found and what you think they
want, so they can correct you early.

Match the effort to the size. A small feature may need one round of questions and one decision.
A new product needs more. If the request is really several features, propose which to do first
and make a spec for that one only.

## 2. Ask

Read [references/questions.md](${CLAUDE_PLUGIN_ROOT}/skills/blueprint/references/questions.md) and choose only the questions whose
answers would change what gets built.

- Start with why: who has the problem, and what happens today without this.
- Ask up to 4 questions at a time with AskUserQuestion, or in plain text if the answer is open.
- For each one, say why it matters, give the options, and put your recommendation first with
  the reason.
- Let each round build on the last. Two rounds are usually enough. Stop when no remaining
  answer would change the design.

## 3. When you are not sure, do not guess

You are sure only when the code, documentation you read in this session, or the user says so.
Remembering it from training is not enough for things that change or carry risk: prices,
limits, library behaviour, security, legal rules, or what real users need.

Check the repo first. If that does not settle it, give the user a research guide, following
[references/research-guide.md](${CLAUDE_PLUGIN_ROOT}/skills/blueprint/references/research-guide.md), and add the item to Open
questions in the spec as `- [ ] R1: ...`. An unchecked item keeps the code locked.

When the user returns, check that what they found answers the question, explain what it means
for the design, and tick the item with the answer and its source. If they get stuck, make the
guide smaller or suggest a quick experiment. If something truly cannot be known yet, it may
move to Risks, but only when the user says they accept that specific risk.

## 4. Compare approaches

For each decision that would be hard to undo or that the user will live with, show 2 or 3 real
approaches. For each: how it works, what you gain, what you give up, and when it breaks.
Include the simplest thing that could work. Recommend one and say what would change your mind.
The user chooses. If they choose against your advice, say what it costs once, then respect it.

Mark each decision as lasting or not. It is lasting if it is hard to undo, affects code beyond
this feature, or would make a new developer ask why the project works this way. Most features
have none or one.

## 5. Write the spec

Copy the structure of [templates/spec.md](${CLAUDE_PLUGIN_ROOT}/skills/blueprint/templates/spec.md) into `specs/<feature>.md`, with a
lowercase hyphenated name. Keep it short enough that the user will really read it. Every
acceptance criterion must be something you can run or observe.

Reread it as if you had never seen this conversation, and fix whatever would be unclear. Then
run this on its own, and fix what it reports before asking the user to accept:

    python3 "${CLAUDE_PLUGIN_ROOT}/scripts/blueprint.py" check <feature>

## 6. Get the trade-offs accepted

In chat, list each decision in one line: what was chosen, what the user gives up, when it breaks,
and whether it is lasting. Add the risks. Link the spec. Ask whether anything is unclear or wrong, then ask them
to type exactly:

> I accept the trade-offs in <feature>

Only that message, typed by the user, unlocks the code. "Looks good" does not, so if they say
that, show the sentence again. If the hook reports the spec is not ready, fix it with them.

If the user wants to skip ahead, do not argue and do not skip. Say that accepting the
trade-offs is what unlocks the code, then take the fastest honest route: put your recommended
answer to every remaining question in one message so they can agree or correct it at once. Open
research items still need an answer.

## 7. Build

Work through the tasks in order, in small steps that each leave the project working. Tick each
task in the spec and say in a sentence or two what you did and why, so the user can follow.

Edit only below the progress marker. If you learn that a decision, criterion or anything else
above it is wrong, stop. Explain what you learned, update the spec, and ask the user to accept
again. The lock closes by itself when that part changes.

## 8. Verify and hand over

Check every acceptance criterion by running it. Record what you ran and what happened under
Verification as `- [x] AC1: <evidence>`. Leave failures unticked and fix them. If only the user
can check something, tell them how and wait for their result.

Then write a decision record for each lasting decision, so the reason outlives this spec:

- Use the project's ADR folder, numbering and format if it has them. Otherwise use `docs/adr/`,
  names like `0001-short-title.md`, and [templates/adr.md](${CLAUDE_PLUGIN_ROOT}/skills/blueprint/templates/adr.md).
- Write it for someone who never saw this conversation, and link the spec.
- If it replaces an older record, change only the old one's status, to "Superseded by" and the
  new record. Never rewrite its reasoning.
- List it in the spec under Decision records as `- D1: docs/adr/0001-short-title.md`.

If no decision is lasting, write "None" there. Fill in the Owner notes, set the Status line to Done, then run:

    python3 "${CLAUDE_PLUGIN_ROOT}/scripts/blueprint.py" finish

Finish by telling the user what was built, how to try it, and the one thing most likely to need
their attention later.
