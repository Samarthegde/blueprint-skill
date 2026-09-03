#!/usr/bin/env python3
"""Blueprint's lock: no code changes until the user accepts the spec's trade-offs.

  arm      run when the skill loads; locks the project, or reports current progress
  check    run by Claude before asking for acceptance; reports what the spec still lacks
  finish   run by Claude after verification; runs the accepted test command, checks that every
           changed file is listed in a task, and closes the blueprint
  serve    run by the user; a read-only progress page at http://127.0.0.1:8790

Hooks:
  gate     PreToolUse; blocks edits and non-read-only commands while locked
  scope    PostToolUse; warns when an edited file is not listed in the current task
  remind   SessionStart; reloads the plan after a resume or a compaction
  prompt   UserPromptSubmit; the only place acceptance or cancellation happens

A spec is a folder, specs/<feature>/. requirements.md and tests.md are what the user accepts,
so changing them locks the code again. tasks.md is written after that and changes freely.

This stops an assistant from drifting. It is not a security sandbox.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import date
from fnmatch import fnmatch
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
SKILL = PLUGIN / "skills" / "blueprint"
ACCEPTED_FILES = ("requirements.md", "tests.md")
SPEC_FILES = (*ACCEPTED_FILES, "tasks.md")
SECTIONS = ["Scope", "Why", "Goals", "Non-goals", "How it works", "Decisions",
            "Acceptance criteria", "Risks", "Open questions"]
DECISION_FIELDS = ["Chosen", "Why", "You give up", "Breaks when", "Rejected", "Lasting"]
TEST_FIELDS = ["Check", "Expect", "Edge cases"]
KINDS = {"prototype": "Prototype", "mvp": "MVP", "change": "Change to an existing feature",
         "new": "New feature"}
DELIVERIES = {"in phases": "In phases", "in one go": "In one go"}
RECORD_FOLDERS = {"adr", "adrs", "decisions"}
BIG_FILE = 8 * 1024 * 1024  # larger files are compared by size and time, not by content

ACCEPT = re.compile(r"\s*i accept the trade-?\s?offs (?:in|for) ([a-z0-9][a-z0-9-]*)[.!]?\s*", re.I)
CANCEL = re.compile(r"\s*cancel (?:the )?blueprint[.!]?\s*", re.I)


# --- project and state -------------------------------------------------------

def find_root(start):
    start = Path(start).resolve()
    chain = [start, *start.parents]
    for test in (".blueprint/state.json", ".git"):
        for folder in chain:
            if (folder / test).exists():
                return folder
    return start


def state_path(root):
    return root / ".blueprint" / "state.json"


def load_state(root):
    """None means no blueprint is running. An unreadable state counts as locked."""
    path = state_path(root)
    if not path.exists():
        return None
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(root, state):
    path = state_path(root)
    path.parent.mkdir(exist_ok=True)
    (path.parent / ".gitignore").write_text("*\n", encoding="utf-8")
    path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def baseline_path(root):
    return root / ".blueprint" / "baseline.json"


def clear_state(root):
    state_path(root).unlink()
    baseline_path(root).unlink(missing_ok=True)


# --- reading a spec ----------------------------------------------------------

def read_spec(root, feature, name):
    """The text of one spec file, or "" if it does not exist yet."""
    try:
        return (root / "specs" / feature / name).read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def accepted_hash(root, feature):
    parts = [read_spec(root, feature, name).strip() for name in ACCEPTED_FILES]
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def section(text, name):
    match = re.search(rf"^## {re.escape(name)}[ \t]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    return match.group(1).strip() if match else None


def has_field(block, field):
    """The field has a value on its own line or in an indented list below it."""
    return re.search(rf"^- \*\*{field}:\*\*(?:[ \t]*|[ \t]*\n+[ \t]+)\S", block, re.M)


def criteria(requirements):
    return re.findall(r"^- (AC\d+):", section(requirements, "Acceptance criteria") or "", re.M)


def decisions(requirements):
    """Each decision as (label, text), such as ("D1", "D1: ...")."""
    text = section(requirements, "Decisions") or ""
    blocks = re.split(r"^### (?=D\d+)", text, flags=re.M)[1:]
    return [(re.match(r"D\d+", block).group(), block) for block in blocks]


def lasting(block):
    """True or False from the decision's Lasting line, or None if it says neither."""
    match = re.search(r"^- \*\*Lasting:\*\*[ \t]*(yes|no)\b", block, re.M | re.I)
    return match.group(1).lower() == "yes" if match else None


def planned_tests(tests):
    """The planned test for each criterion, such as {"AC1": "AC1: ..."}."""
    blocks = re.split(r"^## (?=AC\d+)", tests, flags=re.M)[1:]
    return {re.match(r"AC\d+", block).group(): block for block in blocks}


def read_scope(requirements):
    """(kind, delivery) from the Scope section, each None when missing or not one of the choices."""
    text = section(requirements, "Scope") or ""

    def choice(field, options):
        match = re.search(rf"^- \*\*{field}:\*\*[ \t]*(.+)$", text, re.M)
        value = match.group(1).strip().lower() if match else ""
        return next((name for start, name in options.items() if value.startswith(start)), None)

    return choice("Kind", KINDS), choice("Delivery", DELIVERIES)


def read_test_command(tests):
    """(command, problem) from the Test command line. No command means nothing is automated."""
    match = re.search(r"^[-* \t]*Test command[ \t:*]*(.*)$", tests, re.M | re.I)
    value = match.group(1).strip() if match else ""
    quoted = re.match(r"`([^`]+)`", value)
    if quoted:
        return quoted.group(1).strip(), None
    if re.match(r"none\b\W*\w", value, re.I):
        return None, None
    return None, ('tests.md must give the test command, as "Test command: `...`", '
                  'or say "Test command: None" and the reason')


def spec_problems(requirements, tests):
    """Reasons this spec is not ready to be accepted."""
    problems = []
    for name, text in (("requirements.md", requirements), ("tests.md", tests)):
        if not text.strip():
            problems.append(f"{name} is missing or empty")
        elif "<fill:" in text:
            problems.append(f"{name} still has template placeholders (<fill: ...>)")
    if not requirements.strip():
        return problems

    for name in SECTIONS:
        if not section(requirements, name):
            problems.append(f"section '{name}' is missing or empty")
    kind, delivery = read_scope(requirements)
    if section(requirements, "Scope") and not kind:
        problems.append("Scope must say Kind: " + ", ".join(KINDS.values()))
    if section(requirements, "Scope") and not delivery:
        problems.append("Scope must say Delivery: In phases, or In one go")

    if not decisions(requirements):
        problems.append("no decisions are recorded (### D1: ...)")
    for label, block in decisions(requirements):
        for field in DECISION_FIELDS:
            if not has_field(block, field):
                problems.append(f"{label} does not say '{field}'")
            elif field == "Lasting" and lasting(block) is None:
                problems.append(f"{label}: 'Lasting' must start with Yes or No")

    for item in re.findall(r"^- \[ \] *(.*)", section(requirements, "Open questions") or "", re.M):
        problems.append(f"open question not answered: {item}")

    wanted, planned = criteria(requirements), planned_tests(tests)
    if not wanted:
        problems.append("no acceptance criteria are recorded (- AC1: ...)")
    for label in wanted:
        if label not in planned:
            problems.append(f"tests.md does not say how {label} will be proven (## {label}: ...)")
            continue
        for field in TEST_FIELDS:
            if not has_field(planned[label], field):
                problems.append(f"the test for {label} does not say '{field}'")
    for label in planned:
        if label not in wanted:
            problems.append(f"tests.md covers {label}, which is not in requirements.md")
    problem = read_test_command(tests)[1]
    if tests.strip() and problem:
        problems.append(problem)
    return problems


def read_tasks(tasks):
    """Each task as {"name", "done", "files", "phase"}; files is None when the task has no Files
    line, and phase is the "### Phase ..." heading above it, or None."""
    found = []
    text = section(tasks, "Tasks") or ""
    headings = [(m.start(), m.group(1).strip()) for m in re.finditer(r"^###[ \t]+(.+)$", text, re.M)]
    pattern = r"^- \[([ xX])\] (T\d+:.*)\n?((?:(?:[ \t]+.*|[ \t]*)(?:\n|\Z))*)"
    for match in re.finditer(pattern, text, re.M):
        mark, name, details = match.groups()
        phase = next((title for start, title in reversed(headings) if start < match.start()), None)
        line = re.search(r"^[ \t]+- (?:\*\*)?Files:(?:\*\*)?[ \t]*(\S.*)", details, re.M)
        files = None
        if line:
            files = []
            for part in filter(str.strip, line.group(1).split(",")):
                files += re.findall(r"`([^`]+)`", part) or [part.split()[0]]
        found.append({"name": name.strip(), "done": mark != " ", "files": files, "phase": phase})
    return found


def current_task(tasks):
    return next((task for task in tasks if not task["done"]), None)


def task_problems(tasks_text):
    """Reasons tasks.md is not ready for building to start."""
    tasks = read_tasks(tasks_text)
    if not tasks:
        return ["tasks.md has no tasks yet (- [ ] T1: ...)"]
    problems = [f"{t['name'].split(':')[0]} has no 'Files:' line" for t in tasks if not t["files"]]
    if "<fill:" in tasks_text:
        problems.append("tasks.md still has template placeholders (<fill: ...>)")
    return problems


def is_accepted(root, state):
    """Accepted, and what was accepted has not changed since."""
    feature = state.get("feature")
    return (state.get("status") == "accepted" and bool(feature)
            and accepted_hash(root, feature) == state.get("hash"))


def record_problems(root, feature, requirements, tasks):
    """Lasting decisions that do not have a finished decision record (ADR)."""
    problems = []
    for label, block in decisions(requirements):
        if not lasting(block):
            continue
        match = re.search(rf"^- {label}:[ \t]*`?([^\s`]+\.md)\b",
                          section(tasks, "Decision records") or "", re.M)
        if not match:
            problems.append(f"{label} is lasting but no record is listed under Decision records")
            continue
        path = (root / match.group(1)).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            problems.append(f"{label}: {match.group(1)} does not exist in this project")
            continue
        record = path.read_text(encoding="utf-8")
        if "<fill:" in record:
            problems.append(f"{label}: {match.group(1)} still has template placeholders")
        if f"specs/{feature}/" not in record:
            problems.append(f"{label}: {match.group(1)} does not link to specs/{feature}/")
    return problems


# --- read-only shell commands ------------------------------------------------

SAFE = {"basename", "cat", "cd", "cut", "date", "diff", "dirname", "du", "echo", "file",
        "find", "git", "grep", "head", "jq", "ls", "pwd", "realpath", "rg", "stat", "tail",
        "test", "tr", "true", "wc", "which"}
SAFE_GIT = {"blame", "diff", "grep", "log", "ls-files", "rev-parse", "show", "status"}
BAD_FLAGS = {
    "find": ("-exec", "-ok", "-delete", "-fprint", "-fls"),
    "rg": ("--pre", "--hostname-bin"),
    "git": ("--output", "-O", "--open-files", "--ext-diff", "--textconv"),
    "date": ("-s", "--s"),
    "file": ("-C", "--compile"),
}
NULL_REDIRECT = re.compile(r">{1,2}[ \t]*/dev/null(?=[\s;|&]|$)|>&[12](?=[\s;|&]|$)")


def split_command(command):
    """Split one line of shell into word lists, or return None if it could hide a write."""
    if "\n" in command or "\r" in command:
        return None
    parts, words, word, quote, i = [], [], None, None, 0
    while i < len(command):
        c = command[i]
        if quote == "'":
            if c == "'":
                quote = None
            else:
                word += c
        elif c == "`" or (c == "$" and command[i + 1:i + 2] in ("(", "{")):
            return None
        elif c == "\\":
            i += 1
            word = (word or "") + command[i:i + 1]
        elif quote == '"':
            if c == '"':
                quote = None
            else:
                word += c
        elif c == "$" and command[i + 1:i + 2] in ("'", '"'):
            return None
        elif c in "'\"":
            quote, word = c, word or ""
        elif c in "(){}<":
            return None
        elif c == ">":
            match = NULL_REDIRECT.match(command, i)
            if not match:
                return None
            i = match.end()
            continue
        elif c in " \t;|&":
            if word is not None:
                words.append(word)
                word = None
            if c in ";|&":
                parts.append(words)
                words = []
        else:
            word = (word or "") + c
        i += 1
    if quote:
        return None
    if word is not None:
        words.append(word)
    parts.append(words)
    return [p for p in parts if p]


def is_read_only(command):
    parts = split_command(command)
    if not parts:
        return False
    for name, *args in parts:
        if name not in SAFE:
            return False
        if name == "git" and (not args or args[0] not in SAFE_GIT):
            return False
        if any(a.startswith(BAD_FLAGS.get(name, ())) for a in args if name in BAD_FLAGS):
            return False
    return True


def is_spec_check(command):
    """This script's own `check` is the one program allowed to run while locked."""
    parts = split_command(command) or []
    if len(parts) != 1 or len(parts[0]) != 4:
        return False
    program, script, action, _ = parts[0]
    return (program == "python3" and action == "check"
            and os.path.realpath(script) == os.path.realpath(__file__))


# --- proof at the end: changed files and tests -------------------------------

def no_task_needed(path):
    """Spec files and decision records belong to every feature, so no task has to list them."""
    return path.parts[0] == "specs" or path.parent.name in RECORD_FOLDERS


def matches(path, patterns):
    """True if one of a task's Files entries covers the path, by name, wildcard or folder."""
    for pattern in patterns:
        pattern = pattern.removeprefix("./")
        if fnmatch(path.as_posix(), pattern) or path.is_relative_to(pattern.rstrip("/")):
            return True
    return False


def snapshot(root, seconds):
    """A fingerprint of every file git does not ignore. None if git cannot list them in time."""
    deadline = time.monotonic() + seconds
    try:
        listing = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=root, capture_output=True, timeout=seconds)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if listing.returncode:
        return None
    files = {}
    for name in filter(None, listing.stdout.decode("utf-8", "replace").split("\0")):
        if time.monotonic() > deadline:
            return None
        path = root / name
        try:
            if path.is_symlink():
                files[name] = "link " + os.readlink(path)
            elif path.is_file():    # not a deleted file, a submodule or a nested repository
                info = path.stat()
                big = info.st_size > BIG_FILE
                files[name] = (f"big {info.st_size} {info.st_mtime_ns}" if big
                               else hashlib.sha256(path.read_bytes()).hexdigest())
        except OSError:
            pass                    # an unreadable file is left out of every snapshot
    return files


def record_baseline(root, feature):
    """Remember the project's files at the first acceptance, for finish to compare against."""
    path = baseline_path(root)
    try:
        if json.loads(path.read_text(encoding="utf-8"))["feature"] == feature:
            return                  # accepted again after a change: the first record still counts
    except (OSError, ValueError, KeyError, TypeError):
        pass
    path.write_text(json.dumps({"feature": feature, "files": snapshot(root, 10)}),
                    encoding="utf-8")


def unlisted_changes(root, feature):
    """Files that changed since acceptance and that no task lists. None if that is unknown."""
    try:
        baseline = json.loads(baseline_path(root).read_text(encoding="utf-8"))
        before = baseline["files"] if baseline["feature"] == feature else None
    except (OSError, ValueError, KeyError, TypeError):
        before = None
    now = snapshot(root, 60) if before is not None else None
    if now is None:
        return None
    changed = {name for name in now if before.get(name) != now[name]}
    deleted = [name for name in before if name not in now and not os.path.lexists(root / name)]
    if deleted:     # deleting a file that git now ignores, such as a cache, is not a change
        ignored = subprocess.run(["git", "check-ignore", "-z", "--stdin"], cwd=root,
                                 input="\0".join(deleted).encode(), capture_output=True).stdout
        changed.update(set(deleted) - set(ignored.decode("utf-8", "replace").split("\0")))
    tasks = read_tasks(read_spec(root, feature, "tasks.md"))
    listed = [pattern for task in tasks for pattern in task["files"] or []]
    return sorted(name for name in changed
                  if not no_task_needed(Path(name)) and not matches(Path(name), listed))


def run_tests(root, command):
    """Run the accepted test command in the project folder. Returns what went wrong, or None."""
    limit = int(os.environ.get("BLUEPRINT_TEST_TIMEOUT", 540))
    print(f"Running the accepted test command: {command}", flush=True)
    try:
        result = subprocess.run(command, shell=True, executable=shutil.which("bash"), cwd=root,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, errors="replace",
                                timeout=limit)
    except subprocess.TimeoutExpired:
        return (f"the test command did not finish within {limit} seconds. If it only needs "
                "longer, run finish with BLUEPRINT_TEST_TIMEOUT set to more seconds.")
    if result.returncode:
        tail = "\n".join(result.stdout.splitlines()[-30:])[-3000:]
        return f"the test command failed with exit code {result.returncode}:\n{tail}"
    return None


# --- hooks -------------------------------------------------------------------

def deny(reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}))


def tell(event_name, context, to_user=None):
    output = {"hookSpecificOutput": {"hookEventName": event_name, "additionalContext": context}}
    if to_user:
        output["systemMessage"] = to_user
    print(json.dumps(output))


def edited_file(event, root):
    """The real path of the file a tool call edits, or None for other tools."""
    args = event.get("tool_input") or {}
    path = args.get("file_path") or args.get("notebook_path")
    return Path(os.path.realpath(root / path)) if path else None


def build_steps(root, feature):
    """The build half of the skill, with only the templates this feature still needs."""
    text = (SKILL / "references/build.md").read_text(encoding="utf-8")
    parts = [text.replace("${CLAUDE_PLUGIN_ROOT}", str(PLUGIN))]
    if not read_spec(root, feature, "tasks.md"):
        parts.append("# Tasks template\n\n" + (SKILL / "templates/tasks.md").read_text("utf-8"))
    if any(lasting(block) for _, block in decisions(read_spec(root, feature, "requirements.md"))):
        parts.append("# Decision record template\n\n"
                     + (SKILL / "templates/adr.md").read_text("utf-8"))
    return "\n".join(parts)


def shorten(text, limit=2000):
    """Hook messages have a size limit, so a very long section is cut at a line break."""
    if len(text) <= limit:
        return text
    return text[:limit].rsplit("\n", 1)[0] + "\n(cut short; the rest is in requirements.md)"


def bullets(problems):
    return "\n".join(f"- {p}" for p in problems)


def gate(event, root):
    state = load_state(root)
    if state is None:
        return
    target = edited_file(event, root)
    command = (event.get("tool_input") or {}).get("command", "")
    if ".blueprint/" in command or (target and target.is_relative_to(root / ".blueprint")):
        return deny("Blueprint: its state is changed only by the user's own messages.")

    accepted = is_accepted(root, state)
    problems = task_problems(read_spec(root, state["feature"], "tasks.md")) if accepted else []
    if accepted and not problems:
        return
    if target:
        if target.parent.parent == root / "specs" and target.name in SPEC_FILES:
            return
    elif event.get("tool_name") in ("Bash", "Monitor"):
        if is_read_only(command) or is_spec_check(command):
            return

    allowed = ("You may read, run simple one-line read-only commands (ls, cat, grep, git log...), "
               "and write requirements.md, tests.md and tasks.md in specs/<feature>/. "
               "Do not look for a way around this. ")
    if accepted:
        return deny(f"Blueprint: the trade-offs are accepted, but specs/{state['feature']}/tasks.md "
                    f"must be ready before any code changes:\n{bullets(problems)}\n{allowed}")
    why = "the user has not accepted the trade-offs yet"
    if state.get("status") == "accepted":
        why = "requirements.md or tests.md changed, so the user must accept them again"
    deny(f"Blueprint: code is locked because {why}. {allowed}Continue the questions, or show the "
         "trade-offs and ask the user to type: I accept the trade-offs in <feature>")


def scope(event, root):
    state = load_state(root)
    target = edited_file(event, root)
    if state is None or not target or not is_accepted(root, state):
        return
    if not target.is_relative_to(root):
        return
    path = target.relative_to(root)
    if no_task_needed(path):
        return
    tasks_file = f"specs/{state['feature']}/tasks.md"
    task = current_task(read_tasks(read_spec(root, state["feature"], "tasks.md")))
    if task is None:
        return tell("PostToolUse", f"Blueprint scope check: you edited {path}, but every task in "
                    f"{tasks_file} is done. Add a task for this change, or undo it.")
    if matches(path, task["files"] or []):
        return
    tell("PostToolUse", f"Blueprint scope check: you edited {path}, which is not listed for the "
         f"current task ({task['name']}). Stop and decide. If the task needs it, add it to that "
         f"task's Files line in {tasks_file} and tell the user why. If not, undo the edit.")


def remind(event, root):
    state = load_state(root)
    if state is None:
        return
    if not is_accepted(root, state):
        return tell("SessionStart", "Blueprint is running and code is LOCKED until the user accepts "
                    f"the trade-offs. {drafts(root)} If you no longer have the Blueprint "
                    "steps, load the blueprint skill again; it continues from here.")
    feature = state["feature"]
    requirements = read_spec(root, feature, "requirements.md")
    tasks = read_tasks(read_spec(root, feature, "tasks.md"))
    task = current_task(tasks)
    now = "all tasks are done; continue with verification" if tasks else "write tasks.md"
    if task:
        now = f"{task['name']}\nFiles: {', '.join(task['files'] or ['not listed'])}"
        if task["phase"]:
            now += (f"\nPhase: {task['phase']}. When its last task is done, stop and show the user "
                    "what works before starting the next phase.")
    # A resumed session still has the build steps in its history. The others do not.
    steps = "" if event.get("source") == "resume" else (
        "Follow the steps below. You do not need to load the blueprint skill.\n\n"
        + build_steps(root, feature))
    tell("SessionStart", f"""Blueprint is building '{feature}'. The user accepted this plan, so follow it.

Current task ({sum(t['done'] for t in tasks)} of {len(tasks)} done): {now}

Do NOT build these (non-goals):
{shorten(section(requirements, 'Non-goals'))}

Acceptance criteria:
{shorten(section(requirements, 'Acceptance criteria'))}

Read specs/{feature}/ before you continue. Changing requirements.md or tests.md locks the code. If the user asks for something unrelated, just do that.

{steps}""")


def prompt(event, root):
    text = event.get("prompt") or event.get("user_prompt") or ""
    state = load_state(root)
    if state is None:
        return

    if CANCEL.fullmatch(text):
        clear_state(root)
        return tell("UserPromptSubmit",
                    "The user cancelled the blueprint. Do not build the feature. Keep its spec "
                    "folder and record 'Status: Cancelled' at the top of tasks.md there.",
                    "Blueprint cancelled. The lock is off and the spec is kept.")

    match = ACCEPT.fullmatch(text)
    if not match:
        return
    feature = match.group(1).lower()
    if not (root / "specs" / feature).is_dir():
        return tell("UserPromptSubmit",
                    f"NOT accepted: specs/{feature}/ does not exist. Code is still locked.",
                    f"Blueprint: specs/{feature}/ does not exist. Code is still locked.")
    problems = spec_problems(*(read_spec(root, feature, name) for name in ACCEPTED_FILES))
    if problems:
        return tell("UserPromptSubmit",
                    f"NOT accepted. Code is still locked. Fix these with the user:\n{bullets(problems)}",
                    f"Blueprint: the spec is not ready, so code is still locked.\n{bullets(problems)}")
    save_state(root, {"status": "accepted", "feature": feature,
                      "hash": accepted_hash(root, feature), "accepted_on": date.today().isoformat()})
    record_baseline(root, feature)
    command = read_test_command(read_spec(root, feature, "tests.md"))[0]
    tell("UserPromptSubmit",
         f"The user accepted the trade-offs in specs/{feature}/. Write tasks.md first, which "
         "unlocks the code. Do not edit requirements.md or tests.md; changing them locks the "
         f"code again. Follow these steps now.\n\n{build_steps(root, feature)}",
         f"Blueprint: trade-offs accepted for {feature}. To watch progress in your browser, run: "
         f'python3 "{PLUGIN / "scripts" / "blueprint.py"}" serve. ' + (
             f"Before it can finish, Blueprint will run: {command}" if command
             else "No test command was accepted, so Blueprint will not run tests."))


# --- commands run by the skill -----------------------------------------------

def drafts(root):
    names = sorted(path.parent.name for path in root.glob("specs/*/requirements.md")
                   if not (path.parent / "tasks.md").exists())
    if names:
        return "Drafts: " + ", ".join(f"specs/{name}/" for name in names) + "."
    return "No requirements are written yet."


def arm(root):
    state = load_state(root)
    if state is None:
        baseline_path(root).unlink(missing_ok=True)
        save_state(root, {"status": "locked"})
        print("Code is now LOCKED. This is a new blueprint. Start at step 1.")
    elif is_accepted(root, state):
        print(f"specs/{state['feature']}/ is already ACCEPTED. Skip the planning steps, read it "
              "and continue with the build steps below. A different feature must wait until this one is finished, or the user types: "
              f"cancel blueprint\n\n{build_steps(root, state['feature'])}")
    else:
        print("A blueprint is already in progress and code is LOCKED. "
              f"{drafts(root)} Continue from where it stopped.")


def check(root, feature):
    problems = spec_problems(*(read_spec(root, feature, name) for name in ACCEPTED_FILES))
    if problems:
        sys.exit(f"specs/{feature}/ is not ready to be accepted:\n{bullets(problems)}")
    command = read_test_command(read_spec(root, feature, "tests.md"))[0]
    print("Ready. The user can now be asked to accept it. " + (
        f"Show them the test command too, because it will run on their machine: {command}"
        if command else "Tell them that no test command will be run."))


def finish(root):
    state = load_state(root)
    if state is None:
        sys.exit("No blueprint is running.")
    if not is_accepted(root, state):
        sys.exit("Cannot finish: the current spec has not been accepted.")
    feature = state["feature"]
    requirements = read_spec(root, feature, "requirements.md")
    text = read_spec(root, feature, "tasks.md")
    results = section(text, "Results") or ""
    command, problem = read_test_command(read_spec(root, feature, "tests.md"))

    problems = task_problems(text)
    problems += [f"task not done: {task['name']}" for task in read_tasks(text) if not task["done"]]
    problems += [f"no passing evidence for {label} under Results" for label in criteria(requirements)
                 if not re.search(rf"^- \[x\] {label}:[ \t]*\S", results, re.M | re.I)]
    problems += record_problems(root, feature, requirements, text)
    problems += [problem] if problem else []
    unlisted = unlisted_changes(root, feature)
    if unlisted:
        more = f" and {len(unlisted) - 20} more" if len(unlisted) > 20 else ""
        problems.append(
            "changed since the spec was accepted, but not listed in any task: "
            f"{', '.join(unlisted[:20])}{more}. For each one, add it to the Files line of the "
            "task that needed it, or undo the change. A generated file belongs in .gitignore, "
            "which then needs listing too. If you did not change a file, ask the user; a change "
            "from elsewhere, such as a pull, goes in a ticked task of its own.")
    if problems:
        sys.exit(f"Cannot finish:\n{bullets(problems)}")
    # The slow check comes last, and only once everything else is in order.
    failure = run_tests(root, command) if command else None
    if failure:
        sys.exit(f"Cannot finish: {failure}")
    clear_state(root)
    tested = ("The test command passed." if command
              else "No test command was accepted, so no tests were run.")
    files = ("Every changed file is listed in a task." if unlisted is not None
             else "Changed files were not checked, because git could not list the project's files.")
    print(f"Finished {feature}. Every acceptance criterion has recorded evidence. {tested} {files}")


# --- progress page -----------------------------------------------------------

STAGES = {
    "idle": "No feature in progress",
    "planning": "Planning",
    "reaccept": "Needs accepting again",
    "tasks": "Writing tasks",
    "building": "Building",
    "verifying": "Checking",
}


def bullet_items(text):
    return [line[2:].strip() for line in (text or "").splitlines() if line.startswith("- ")]


def spec_status(root, name):
    """The Status line in tasks.md, or where an unaccepted spec has got to."""
    match = re.search(r"^Status:[ \t]*(\S.*?)[ \t]*$", read_spec(root, name, "tasks.md"), re.M)
    if match:
        return match.group(1)
    return "Draft" if read_spec(root, name, "requirements.md") else "Empty"


def progress(root):
    """Everything the progress page shows, read from Blueprint's files. It changes nothing."""
    specs_folder = root / "specs"
    names = sorted(p.name for p in specs_folder.iterdir() if p.is_dir()) if specs_folder.is_dir() else []
    data = {"project": root.name, "stage": "idle", "feature": None, "drafts": [],
            "kind": None, "delivery": None,
            "tasks": [], "criteria": [], "non_goals": [], "test_command": None,
            "specs": [{"name": name, "status": spec_status(root, name)} for name in names]}
    state = load_state(root)
    if state is None:
        return data

    if not is_accepted(root, state):
        if state.get("status") == "accepted" and state.get("feature"):
            data.update(stage="reaccept", feature=state["feature"])
        else:
            data["stage"] = "planning"
        for name in names:
            requirements = read_spec(root, name, "requirements.md")
            if requirements and not read_spec(root, name, "tasks.md") or name == data["feature"]:
                tests = read_spec(root, name, "tests.md")
                data["drafts"].append({
                    "name": name, "has_tests": bool(tests),
                    "missing": spec_problems(requirements, tests)})
        return data

    feature = state["feature"]
    requirements = read_spec(root, feature, "requirements.md")
    tasks_text = read_spec(root, feature, "tasks.md")
    results = section(tasks_text, "Results") or ""
    tasks = read_tasks(tasks_text)
    current = current_task(tasks)
    stage = "tasks" if task_problems(tasks_text) else "building" if current else "verifying"
    data.update(
        stage=stage, feature=feature,
        test_command=read_test_command(read_spec(root, feature, "tests.md"))[0],
        non_goals=bullet_items(section(requirements, "Non-goals")),
        kind=read_scope(requirements)[0], delivery=read_scope(requirements)[1],
        tasks=[{"name": t["name"], "done": t["done"], "current": t is current,
                "files": t["files"] or [], "phase": t["phase"]} for t in tasks])
    for label, text in re.findall(r"^- (AC\d+):[ \t]*(.*)$",
                                  section(requirements, "Acceptance criteria") or "", re.M):
        result = re.search(rf"^- \[([ xX])\] {label}:[ \t]*(.*)$", results, re.M)
        proven = bool(result and result.group(1) != " " and result.group(2).strip())
        data["criteria"].append({"label": label, "text": text.strip(), "proven": proven,
                                 "evidence": result.group(2).strip() if proven else ""})
    return data


def serve(root, port):
    """Serve the progress page on this computer only. It reads Blueprint's files and nothing else."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    template = (PLUGIN / "scripts" / "progress.html").read_text(encoding="utf-8")
    logo = (PLUGIN / ".claude-plugin" / "icon.png").read_bytes()

    def status_json():
        try:
            data = progress(root)
        except Exception as error:  # a half-written file must not stop the page
            data = {"error": f"Could not read the spec files: {error!r}"}
        data["stages"] = STAGES
        return json.dumps(data)

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            allowed = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
            if self.headers.get("Host") not in allowed:   # stops other websites reading it
                return self.send_error(403)
            if self.path == "/":
                # "</" is escaped so spec text can never close the script tag early
                body = template.replace("/*STATUS*/null", status_json().replace("</", "<\\/"))
                kind = "text/html; charset=utf-8"
            elif self.path == "/status":
                body, kind = status_json(), "application/json"
            elif self.path == "/logo.png":
                body, kind = logo, "image/png"
            else:
                return self.send_error(404)
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; connect-src 'self'; img-src 'self'; "
                             "frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    for candidate in range(port, port + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", candidate), Page)
            break
        except OSError:
            continue
    else:
        sys.exit(f"No free port between {port} and {port + 19}. Try: serve --port <number>")
    print(f"Blueprint progress for {root.name}: http://127.0.0.1:{server.server_port}\n"
          "It only reads files. Press Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


HOOKS = {"gate": gate, "scope": scope, "remind": remind, "prompt": prompt}
COMMANDS = {"arm": arm, "check": check, "finish": finish}


def main():
    name, *args = sys.argv[1:] or [""]
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if name in HOOKS:
        event = json.load(sys.stdin)
        HOOKS[name](event, find_root(project or event.get("cwd") or "."))
    elif name == "serve":
        if args and (len(args) != 2 or args[0] != "--port" or not args[1].isdigit()):
            sys.exit("Usage: blueprint.py serve [--port <number>]")
        serve(find_root(project or "."), int(args[1]) if args else 8790)
    elif name in COMMANDS and len(args) == (name == "check"):
        COMMANDS[name](find_root(project or "."), *args)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:  # exit code 2 blocks the action, so a crash never unlocks code
        print(f"Blueprint error: {error!r}", file=sys.stderr)
        sys.exit(2)
