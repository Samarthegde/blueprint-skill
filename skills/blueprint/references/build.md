# Build

If `specs/<feature>/tasks.md` does not exist, write it first, using
the tasks template. Code stays locked until it has tasks and each one
lists the files it may change. Order them so each small step leaves the project working, include
the tests in the step they belong to, and show the user the list in a few lines. If running the
code or its tests leaves generated files that git does not ignore, such as caches, add them to
`.gitignore` as part of the first task.

If the Scope says In phases, group the tasks under headings such as `### Phase 1: Search works on
the command line`. Each phase must end with something the user can try. When the last task of a
phase is done, run the test command, tell the user what now works and how to try it, and stop
until they say to continue. This is also a good moment to suggest `/clear`. If the Scope says In
one go, leave out the phase headings and carry on through all the tasks.

If planning took a long conversation or there are more than about 4 tasks, stop once here. Tell the
user the whole plan is saved in files, so they can type `/clear` and then "continue the
blueprint" to free up context, or just say "continue". For smaller work, carry on.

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

Run every check and record what happened in `tasks.md` under Results as `- [x] AC1: <evidence>`.
Leave failures unticked and fix them. If only the user can check something, tell them how and
wait for their result.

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

It runs the test command from `tests.md` itself, and refuses if that fails or if a file changed
that no task lists. Fix what it reports and run it again. Give the call a longer timeout if the
tests take more than a minute.

Finish by telling the user what was built, how to try it, and the one thing most likely to need
their attention later.
