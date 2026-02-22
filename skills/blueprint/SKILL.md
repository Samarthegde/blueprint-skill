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
run simple read-only commands, and write the spec files in `specs/<feature>/`. Never work around
the lock, and never write the acceptance sentence as if the user had said it.

## 1. Look before asking

First read every file in `${CLAUDE_PLUGIN_ROOT}/skills/blueprint/references/` and
`${CLAUDE_PLUGIN_ROOT}/skills/blueprint/templates/`, all in this turn. The later steps use them,
and reading them in a later turn would interrupt the user with a permission request.

Read the code this feature touches, and how similar things are already done. Never ask what the
repo can answer.

Look for decision records (ADRs), usually in `docs/adr/`, `docs/decisions/` or `adr/`, and read
the ones that touch this feature. Treat accepted ones as settled: follow them and do not ask
about them again. If the request conflicts with one, tell the user which one, why it was decided,
and what has changed since. Replacing it is then a decision for this spec.

If the project has neither `AGENTS.md` nor `CLAUDE.md`, offer once to create them, and explain that
they tell every AI agent how this project works. If the user agrees, make it a task: the first
one if the project already has code, or the last one if it is new. Use
[templates/agents.md](${CLAUDE_PLUGIN_ROOT}/skills/blueprint/templates/agents.md) for `AGENTS.md`, and make `CLAUDE.md`
the single line `@AGENTS.md` so there is one source. Write only commands you have run and rules
you have seen in the code, and keep it under a page. If either file exists already, follow it and
leave it alone.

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
questions in `requirements.md` as `- [ ] R1: ...`. An unchecked item keeps the code locked.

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

Make a folder `specs/<feature>/`, with a lowercase hyphenated name, and write two files:

1. `requirements.md`, using [templates/requirements.md](${CLAUDE_PLUGIN_ROOT}/skills/blueprint/templates/requirements.md): why,
   goals, non-goals, decisions, acceptance criteria and risks. Every criterion must be something
   you can run or observe. Name in the non-goals what an eager developer might add anyway.
2. `tests.md`, using [templates/tests.md](${CLAUDE_PLUGIN_ROOT}/skills/blueprint/templates/tests.md): how each criterion will be
   proven, including the edge and failure cases. It comes before the code so that the tests
   check what was agreed, not what was built.

Do not write `tasks.md` yet. Keep both files short enough that the user will really read them.

Reread them as if you had never seen this conversation, and fix whatever would be unclear. Then
run this on its own, and fix what it reports before asking the user to accept:

    python3 "${CLAUDE_PLUGIN_ROOT}/scripts/blueprint.py" check <feature>

## 6. Get the trade-offs accepted

In chat, list each decision in one line: what was chosen, what the user gives up, when it breaks,
and whether it is lasting. Add the risks. Link both files. Ask whether anything is unclear or wrong, then ask them
to type exactly:

> I accept the trade-offs in <feature>

Only that message, typed by the user, unlocks the code. "Looks good" does not, so if they say
that, show the sentence again. If the hook reports the spec is not ready, fix it with them.

If the user wants to skip ahead, do not argue and do not skip. Say that accepting the
trade-offs is what unlocks the code, then take the fastest honest route: put your recommended
answer to every remaining question in one message so they can agree or correct it at once. Open
research items still need an answer.

## 7. Build

First write `specs/<feature>/tasks.md`, using
[templates/tasks.md](${CLAUDE_PLUGIN_ROOT}/skills/blueprint/templates/tasks.md). Code stays locked until it has tasks and each one
lists the files it may change. Order them so each small step leaves the project working, include
the tests in the step they belong to, and show the user the list in a few lines.

Then work through them in order. Tick each task as soon as it is done, because after a break or
a compaction the first unticked task is where you will be told to continue. Say in a sentence
or two what you did and why, so the user can follow.

If a hook says a file is not listed for the current task, stop and decide. If the task needs it,
add it to that task's Files line and tell the user why. If not, undo the edit. Never list files
"just in case".

If you learn that something in `requirements.md` or `tests.md` is wrong, stop. Explain what you
learned, update the file, and ask the user to accept again. The lock closes by itself when
either file changes.

## 8. Verify and hand over

Reread `tests.md`, then compare it with the tests you wrote. Each planned check and edge case
must really be tested, with the expected result unchanged. A test that was loosened, skipped or
rewritten to match the code is a failure, even if it passes.

Run every check and record what happened in `tasks.md` under Results as `- [x] AC1: <evidence>`.
Leave failures unticked and fix them. If only the user can check something, tell them how and
wait for their result.

Then write a decision record for each lasting decision, so the reason outlives this spec:

- Use the project's ADR folder, numbering and format if it has them. Otherwise use `docs/adr/`,
  names like `0001-short-title.md`, and [templates/adr.md](${CLAUDE_PLUGIN_ROOT}/skills/blueprint/templates/adr.md).
- Write it for someone who never saw this conversation, and link `specs/<feature>/requirements.md`.
- If it replaces an older record, change only the old one's status, to "Superseded by" and the
  new record. Never rewrite its reasoning.
- List it in `tasks.md` under Decision records as `- D1: docs/adr/0001-short-title.md`.

If no decision is lasting, write "None" there. Fill in the Owner notes, set the Status line in
`tasks.md` to Done, then run:

    python3 "${CLAUDE_PLUGIN_ROOT}/scripts/blueprint.py" finish

Finish by telling the user what was built, how to try it, and the one thing most likely to need
their attention later.
