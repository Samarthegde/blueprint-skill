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

If the request above is empty, your first message asks what the user wants to build, before you
read or plan anything. Mention that typing `cancel blueprint` removes the lock if they started
Blueprint by mistake.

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

First read these files in `${CLAUDE_PLUGIN_ROOT}/skills/blueprint/`, all in this turn, because reading
them in a later turn would interrupt the user with a permission request:
`references/questions.md`, `references/research-guide.md`, `templates/requirements.md` and
`templates/tests.md`. Read `templates/agents.md` too, but only if the project has neither
`AGENTS.md` nor `CLAUDE.md`.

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

Ask these two questions first, together in one AskUserQuestion call. Recommend an answer to each
from what you found, and say why:

1. **What kind of work is this?** Prototype, MVP, Change to an existing feature, or New feature.
2. **Build it in phases, or in one go?** In phases means you stop after each phase so the user
   can try it. In one go means all tasks, then verification.

Then shape the rest of the process to the answers:

| Kind | Questions | Spec and checks |
|---|---|---|
| Prototype | One short round | Checks by hand are fine; decisions are rarely lasting; say in the non-goals that it is not production-ready |
| MVP | Focus on the smallest version real people can use | Put everything deferred in the non-goals, so nothing is lost |
| Change to an existing feature | Start from how it works today | Show before and after in How it works; include a criterion that everything else still behaves as before |
| New feature | The full process | As described below |

Suggest phases when the work has more than about 4 tasks or parts the user will want to see
first. Record both answers in the Scope section of `requirements.md`.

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

"Continue", "ok" or "just go" is not an answer. If the user says that without bringing the fact,
keep the item open and say plainly what is still unknown and what depends on it. They can bring
the fact, or say they accept that specific risk.

When the user returns, check that what they found answers the question, explain what it means
for the design, and tick the item with the answer and its source, as `- [x] R1: question. Answer. Source: where
it came from`. A ticked item without a source is refused. If they get stuck, make the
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
   check what was agreed, not what was built. Say who checks each one: Automated whenever a test
   can do it, or By you only when a person must look, such as at a page in a browser. Also give
   the quality command: the linter and type checker the project already uses. If it has none,
   suggest adding one in the first task, which is a dependency and so a decision, or write None
   and the reason. For a prototype, None is fine. Give the one test command that runs the automated
   checks. Blueprint runs it itself before the feature can finish.

Do not write `tasks.md` yet. Keep both files short enough that the user will really read them.

Reread them as if you had never seen this conversation, and fix whatever would be unclear. Then
run this on its own, and fix what it reports before asking the user to accept:

    python3 "${CLAUDE_PLUGIN_ROOT}/scripts/blueprint.py" check <feature>

## 6. Get the trade-offs accepted

In chat, list each decision in one line: what was chosen, what the user gives up, when it breaks,
and whether it is lasting. Say which checks are by them, because they will have to do those
themselves before the feature can finish. Unless it is a prototype, tell them that before it
finishes a separate reviewer checks the code with fresh eyes, and they explain the code in their
own words, so they can own it. Add the risks, and the test command, which will run on their machine
before the feature can finish. Link both files. Ask whether anything is unclear or wrong, then
ask them to type exactly:

> I accept the trade-offs in <feature>

Only that message, typed by the user, unlocks the code. "Looks good" does not, so if they say
that, show the sentence again. If the hook reports the spec is not ready, fix it with them.

If the user wants to skip ahead, do not argue and do not skip. Say that accepting the
trade-offs is what unlocks the code, then take the fastest honest route: put your recommended
answer to every remaining question in one message so they can agree or correct it at once. Open
research items still need an answer.

## 7. Build and verify

Once the user accepts, a hook gives you the build steps and templates. Follow them. If they did
not appear, read `${CLAUDE_PLUGIN_ROOT}/skills/blueprint/references/build.md`.
