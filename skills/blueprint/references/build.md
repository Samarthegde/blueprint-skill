# Build

If `specs/<feature>/tasks.md` does not exist, write it first, using
the tasks template. Code stays locked until it has tasks and each one
lists the files it may change. Order them so each small step leaves the project working, include
the tests in the step they belong to, and show the user the list in a few lines. If running the
code or its tests leaves generated files that git does not ignore, such as caches, add them to
`.gitignore` as part of the first task.

If the Scope says In phases, group the tasks under headings such as `### Phase 1: Search works on
the command line`. Each phase must end with something the user can try. When the last task of a
phase is done, run the test command, tell the user what now works and how to try it, as
a short list of exact commands or steps with the expected result. Then stop until they reply. If
they say continue without saying they tried it, carry on, but add each untried item to
`tasks.md` under Not checked by you. Never record it as passed. This is also a good moment to suggest `/clear`. If the Scope says In
one go, leave out the phase headings and carry on through all the tasks.

If planning took a long conversation or there are more than about 4 tasks, stop once here. Tell the
user the whole plan is saved in files, so they can type `/clear` and then "continue the
blueprint" to free up context, or just say "continue". For smaller work, carry on.

Never add a package that is not a decision in `requirements.md`. If you find you need one,
stop and tell the user: adding it means changing the decisions and accepting them again.
`finish` refuses new packages that no decision names.

Write the code as if a careful senior developer will review it, because `finish` scans every
changed line. Leave no TODOs, placeholders, debug prints, commented-out code, silently ignored
errors, switched-off warnings, skipped tests or secrets. Do not remove tests.

Files in `specs/` and decision records in `docs/adr/`, `docs/decisions/`, `docs/architecture/` or
any `adr` or `decisions` folder need no task. If the project keeps its decision records somewhere
else, list them in the hand-over task now, not after the fact.

Then work through them in order. Tick each task as soon as it is done, because after a break or
a compaction the first unticked task is where you will be told to continue. Say in a sentence
or two what you did and why, so the user can follow.

If a hook says a file is not listed for the current task, stop and decide. If the task needs it,
add it to that task's Files line and tell the user why. If not, undo the edit. Never list files
"just in case". Files changed through shell commands count too, because `finish` checks every
changed file against the tasks.

If you learn that something in `requirements.md` or `tests.md` is wrong, stop. Explain what you
learned, update the file, and ask the user to accept again. The lock closes by itself when
either file changes.

# Verify and hand over

Reread `tests.md`, then compare it with the tests you wrote. Each planned check and edge case
must really be tested, with the expected result unchanged. A test that was loosened, skipped or
rewritten to match the code is a failure, even if it passes.

Run every Automated check and record what happened in `tasks.md` under Results as
`- [x] AC1: <evidence>`. Leave failures unticked and fix them.

You cannot check the criteria marked By you, even if a command looks close, such as fetching a
page instead of looking at it. For each one, give the user the exact steps and the expected
result, and ask them to type `checked AC11` once they have seen it work. Only that message
counts, and a hook records it. Then record what they saw under Results. If they say it does not
work, fix it and ask again.

Unless the Scope says Prototype, the code now gets a review from someone who did not write it.
Use the Agent tool with the `blueprint:reviewer` agent, and give it only the feature name:
nothing about how it went or what you think of it. A hook records its verdict and saves its
report as `specs/<feature>/review.md`. Fix every Must fix item, tell the user what you changed,
and ask for a new review; any change to the code after a review makes it stale. Show the user
the Should fix items and let them choose. If the user disagrees with a Must fix item, they can
type `override review: <reason>`; never suggest that as a shortcut.

Then, unless the Scope says Prototype, the user explains the code in their own words, so they
can own it. Ask 2 or 3 questions about this feature's code, such as what happens step by step
when it is used, what happens when something it depends on fails, and where they would look if
it broke. They answer by typing `explain:` followed by the answer, and a hook records it. Check
each answer against the code. If something is wrong or missing, say exactly what and ask that
part again; do not explain it for them before they try. Copy the answers you accept into
`tasks.md` under Explained by you.

Then write a decision record for each lasting decision, so the reason outlives this spec:

- Use the project's ADR folder, numbering and format if it has them. Otherwise use `docs/adr/`,
  names like `0001-short-title.md`, and the decision record template.
- Write it for someone who never saw this conversation, and link `specs/<feature>/requirements.md`.
- If it replaces an older record, change only the old one's status, to "Superseded by" and the
  new record. Never rewrite its reasoning.
- List it in `tasks.md` under Decision records as `- D1: docs/adr/0001-short-title.md`.

If no decision is lasting, write "None" there. Fill in the Owner notes, set the Status line in
`tasks.md` to Done, then run:

    python3 "${CLAUDE_PLUGIN_ROOT}/scripts/blueprint.py" finish

It refuses if a file changed that no task lists, if the changes contain slop or packages
that no decision names, if the user has not explained the code, or if there is no review
with the verdict Ready made after the last code change. Then it runs the quality
command and the test command from `tests.md` itself, and refuses if either fails. Fix the cause
of each slop finding. Only if one is truly intentional, add `blueprint-allow: <reason>` on that
line or the one above; the user is shown every one. Fix what it reports and run it again. Give the call a longer timeout if the
tests take more than a minute.

`finish` also writes `specs/<feature>/pull-request.md` from the spec and the checks. Show it to
the user; it can be the pull request description, so reviewers see the why, the decisions and
the evidence.

Finish by telling the user what was built, how to try it, and the one thing most likely to need
their attention later. List anything under Not checked by you, so nothing untested looks
finished.
