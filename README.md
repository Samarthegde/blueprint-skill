# Blueprint

A Claude Code plugin that asks before it codes. You describe a feature, Claude asks the
questions a senior engineer would, shows what each choice costs, and writes a short spec. Code
stays locked until you accept the trade-offs. Then Claude builds it and checks that it works.

It is made for developers, including junior ones, who want to own a feature from idea to
working code and be able to explain why it is built that way.

## Install

You need Claude Code and Python 3 (available as `python3`).

```
claude plugin marketplace add Samarthegde/blueprint-skill
claude plugin install blueprint@blueprint
```

Then restart Claude Code. To work on Blueprint itself, use the path of your clone instead, such
as `claude plugin marketplace add ./blueprint-skill`.

## Uninstall

If a feature is in progress, type `cancel blueprint` in Claude Code first. Then:

```
claude plugin uninstall blueprint@blueprint
claude plugin marketplace remove blueprint
```

Restart Claude Code. Your specs in `specs/` and any decision records stay in your projects. A
project may still have a `.blueprint/` folder, which only holds Blueprint's own state, so you can
delete it.

## Use

```
/blueprint:blueprint let customers export their orders
```

Claude can also start it by itself when you ask for a new feature. Claude Code may ask your
permission first. If you say no, Blueprint does not run and nothing is locked. In unattended
runs (`claude -p`), add `Skill` to `--allowedTools` or start it with the command above.

1. **Look.** Claude reads your code first, so it does not ask what the code already answers.
2. **Ask.** A few questions at a time, each with a reason and a recommended answer.
3. **Research.** When Claude is not sure, it says so and gives you a guide: where to look, how
   to judge what you find, and what to bring back.
4. **Compare.** For each big decision: what you gain, what you give up, and when it breaks.
5. **Accept.** Read `requirements.md` and `tests.md`, then type `I accept the trade-offs in <feature>`.
6. **Build and verify.** Every acceptance criterion needs recorded evidence, and the tests must
   pass when Blueprint runs them itself.
7. **Record.** Decisions that will outlive the feature are saved as decision records.

## The files

Each feature gets a folder, `specs/<feature>/`:

| File | Written | Holds | After you accept |
|---|---|---|---|
| `requirements.md` | After the questions | Why, non-goals, decisions, acceptance criteria | Locked |
| `tests.md` | Before you accept | How each criterion will be proven, and the test command | Locked |
| `tasks.md` | After you accept, before any code | Steps, files each may change, results | Changes freely |

If the project has no `AGENTS.md` or `CLAUDE.md`, Claude offers to create them, so that every agent
knows how to run the project and what not to break.

## Staying on plan

- **Reminder.** When a session starts, resumes or is compacted, Claude is shown the current task,
  the non-goals and the acceptance criteria again.
- **Clear when you like.** The plan lives in files, so after you accept you can run `/clear` to
  free up context and then say "continue the blueprint".
- **Scope check.** If Claude edits a file the current task does not list, it is told to justify
  the file or undo the edit. This is a warning, not a block, and it does not see files
  changed by shell commands. The changed-files check below does.
- **Test plan.** `tests.md` is locked before the code is written. The test code itself is not
  locked, so Claude compares the two before finishing.
- **Tests at the end.** Before a feature can finish, Blueprint runs the test command from
  `tests.md` itself and refuses if it fails. Checks done by hand still rely on Claude's report.
- **Changed files.** Blueprint records the project's files when you accept. At the end it
  refuses to finish if a file changed that no task lists, however it was changed. In a git
  project it follows `.gitignore`; without git it skips common generated folders such as
  `node_modules`. Your own edits and pulls count too, so Claude asks you about files it did not
  change.
- **No slop.** At the end, Blueprint scans every changed line for leftover TODOs and
  placeholders, debug prints, commented-out code, silently ignored errors, switched-off warnings,
  skipped or removed tests, and secrets. Only an increase over what was there before counts. If
  one is truly intentional, Claude marks the line `blueprint-allow: <reason>`, and you are shown
  every reason.
- **Quality command.** `tests.md` names the project's linter and type checker, and Blueprint runs
  it at the end, like the tests.
- **New packages are decisions.** If a package file gains a dependency that no decision in
  `requirements.md` names, Blueprint refuses to finish until you accept it as a decision.
- **Fresh-eyes review.** Unless it is a prototype, a reviewer agent that never saw the
  conversation reads the spec and the code, and ends with Ready or Changes needed. A hook records
  that verdict directly, so Claude cannot write it, and any later code change makes it stale. If
  you disagree with the reviewer, type `override review: <reason>`; the reason is shown to
  whoever reviews the pull request.
- **Pull request summary.** `finish` writes `specs/<feature>/pull-request.md` from the spec and
  the checks: why, decisions, what changed, how each criterion was checked, the review, anything
  not checked by a person, and your explanations. Use it as the pull request description.
- **Explain it back.** Unless it is a prototype, you explain the code in your own words before it
  finishes, by typing `explain:` and your answer. Claude checks each answer against the code.
- **Checks by you.** Each check in `tests.md` is Automated or By you. Claude cannot mark a check
  by you as done: only you can, by typing `checked AC11` after trying it. "Continue" never counts
  as a check, and anything you skip is listed under Not checked by you, on the progress page
  and in the final summary.

## Watch progress in your browser

Run this in your project folder, then open the address it prints:

```
python3 "<path to Blueprint>/scripts/blueprint.py" serve
```

Blueprint prints this command with the real path when you accept a spec. The page shows the stage,
each task with a tick or a spinner, the acceptance criteria and their evidence, and what is not
being built. It refreshes every second and needs no Anthropic key, because it only reads files.
It follows your system's light or dark mode, and the button in the header switches between them.
It listens on your own computer only (`127.0.0.1`). Use `--port <number>` if port 8790 is taken.

## Decision records (ADRs)

A spec describes one feature. An architecture decision record explains why the project is the way
it is, and stays useful long after the feature ships. Blueprint reads existing records before
asking questions, so settled choices are not reopened by accident. It writes a new one, after
the feature is verified, for each decision marked lasting in the spec. Most features need none
or one.

Records go in your existing ADR folder, or `docs/adr/` if you have none. To change an old
decision, Blueprint writes a new record and marks the old one as superseded.

## The lock

There is no skip option. While code is locked, Claude can read, run simple read-only commands
and version checks such as `node --version`, and write the spec files. The spec is refused if a trade-off or a planned test is missing, or a
question is still open. If `requirements.md` or `tests.md` changes during the build, the code
locks again.

To drop a feature, type `cancel blueprint`. This also removes the lock.

The lock applies to the whole project folder, so other Claude sessions there are locked too.

**What it does not do.** It keeps an assistant from drifting into code early. It is not a
security sandbox. Tools from MCP servers that write files are not blocked, and once code is
unlocked, normal Claude Code permissions apply. If `python3` is missing, the lock cannot run.
The test command in `tests.md` runs on your machine when the feature finishes, so read it
before you accept.

## Develop

```
python3 -m unittest discover -s tests
claude plugin validate .
claude --plugin-dir .
```

| Path | What it is |
|---|---|
| `skills/blueprint/SKILL.md` | The planning steps Claude follows |
| `skills/blueprint/references/build.md` | The build steps, given to Claude after you accept |
| `agents/reviewer.md` | The reviewer that checks the code with fresh eyes |
| `skills/blueprint/templates/` | The formats for every file Blueprint writes |
| `skills/blueprint/references/` (the rest) | The question menu and the research guide format |
| `scripts/blueprint.py` | The lock, the reminder, the checks and the progress page's server |
| `scripts/progress.html` | The progress page |
| `hooks/hooks.json` | Connects that script to Claude Code |

## License

MIT
