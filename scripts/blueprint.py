#!/usr/bin/env python3
"""Blueprint's lock: no code changes until the user accepts the spec's trade-offs.

  arm      run when the skill loads; locks the project, or reports current progress
  check    run by Claude before asking for acceptance; reports what the spec still lacks
  finish   run by Claude after verification; checks that every changed file is listed in a
           task, scans the changes for slop and undecided dependencies, checks that the user has
           explained the code and that a fresh review passed, runs the quality and test commands,
           writes the pull request summary, and closes the blueprint
  serve    run by the user; a read-only progress page at http://127.0.0.1:8790

Hooks:
  gate     PreToolUse; blocks edits and non-read-only commands while locked
  scope    PostToolUse; warns when an edited file is not listed in the current task
  remind   SessionStart; reloads the plan after a resume or a compaction
  reviewed SubagentStop; records the reviewer agent's verdict and saves its report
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
TEST_FIELDS = ["Check", "Expect", "Edge cases", "Who checks"]
KINDS = {"prototype": "Prototype", "mvp": "MVP", "change": "Change to an existing feature",
         "new": "New feature"}
DELIVERIES = {"in phases": "In phases", "in one go": "In one go"}
RECORD_FOLDERS = {"adr", "adrs", "decisions", "decision-records", "architecture-decisions",
                  "architecture"}
BIG_FILE = 8 * 1024 * 1024  # larger files are compared by size and time, not by content
# Without git there is no .gitignore to follow, so these generated folders are skipped instead.
SKIP_FOLDERS = {".git", ".hg", ".svn", ".blueprint", "node_modules", ".venv", "venv", "__pycache__",
                ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox", ".nox", "dist", "build",
                "out", ".next", ".nuxt", ".svelte-kit", "target", ".gradle", ".idea", ".vscode",
                "coverage", ".cache", ".parcel-cache", ".turbo", ".terraform"}
WALK_LIMIT = 50_000         # more files than this without git, and the record is skipped

ACCEPT = re.compile(r"\s*i accept the trade-?\s?offs (?:in|for) ([a-z0-9][a-z0-9-]*)[.!]?\s*", re.I)
EXPLAIN = re.compile(r"\s*explain\s*:\s*(\S.*)", re.I | re.S)
EXPLAIN_WORDS = 15          # a shorter explanation is not counted
CHECKED = re.compile(r"\s*checked\s+(AC\d+(?:\s*(?:,|and|&)\s*AC\d+)*)[.!]?\s*", re.I)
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


def list_items(text):
    """The items of a markdown list, each with its wrapped lines joined, without the "- "."""
    items = []
    for line in (text or "").splitlines():
        if re.match(r"- ", line):
            items.append(line[2:].strip())
        elif items and items[-1] and line.strip() and not line.lstrip().startswith(("#", "- ")) and (
                line[:1] in " \t" or not items[-1].endswith(":")):
            items[-1] += " " + line.strip()
        elif not line.strip() or line.startswith("#"):
            items.append(None)      # a blank line or heading ends the item before it
    return [item for item in items if item]


def item_value(text, prefix):
    """The rest of the list item that starts with prefix, such as "**Chosen:**" or "AC1:"."""
    for item in list_items(text):
        if item.startswith(prefix):
            return item[len(prefix):].strip()
    return None


def criteria_texts(requirements):
    """[(label, full text)] for each acceptance criterion."""
    found = []
    for item in list_items(section(requirements, "Acceptance criteria")):
        match = re.match(r"(AC\d+):\s*(.*)", item)
        if match:
            found.append((match.group(1), match.group(2)))
    return found


def evidence(results, label):
    """(ticked, evidence) recorded under Results for a criterion."""
    for item in list_items(results):
        match = re.match(rf"\[([ xX])\] {label}:\s*(.*)", item)
        if match:
            return match.group(1) != " ", match.group(2).strip()
    return False, ""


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


def read_command(tests, label):
    """(command, problem) from a line such as "Test command: `pytest`". None means none is run."""
    match = re.search(rf"^[-* \t]*{label}[ \t:*]*(.*)$", tests, re.M | re.I)
    value = match.group(1).strip() if match else ""
    quoted = re.match(r"`([^`]+)`", value)
    if quoted:
        return quoted.group(1).strip(), None
    if re.match(r"none\b\W*\w", value, re.I):
        return None, None
    return None, (f'tests.md must give the {label.lower()}, as "{label}: `...`", '
                  f'or say "{label}: None" and the reason')


def read_test_command(tests):
    """No test command means nothing is automated."""
    return read_command(tests, "Test command")


def read_quality_command(tests):
    """The linter or type checker, such as `ruff check . && mypy .`."""
    return read_command(tests, "Quality command")


def checker(block):
    """Who checks a planned test: 'automated', 'you', or None if it does not say."""
    match = re.search(r"^- \*\*Who checks:\*\*[ \t]*(.+)$", block, re.M)
    value = match.group(1).strip().lower() if match else ""
    if value.startswith("automated"):
        return "automated"
    return "you" if value.startswith(("by you", "you", "by the user", "the user")) else None


def checked_by_you(tests):
    """The criteria that only a person can check, such as by looking in a browser."""
    return [label for label, block in planned_tests(tests).items() if checker(block) == "you"]


def by_number(labels):
    return sorted(set(labels), key=lambda label: int(label[2:]))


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

    questions = section(requirements, "Open questions") or ""
    for item in re.findall(r"^- \[ \] *(.*)", questions, re.M):
        problems.append(f"open question not answered: {item}")
    for item in re.findall(r"^- \[[xX]\] *(.*)", questions, re.M):
        if "source" not in item.lower():
            problems.append(f"answered without a source, so it may be a guess: {item}")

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
            elif field == "Who checks" and not checker(planned[label]):
                problems.append(f"the test for {label}: 'Who checks' must be Automated or By you")
    for label in planned:
        if label not in wanted:
            problems.append(f"tests.md covers {label}, which is not in requirements.md")
    command, problem = read_test_command(tests)
    if tests.strip() and problem:
        problems.append(problem)
    quality_problem = read_quality_command(tests)[1]
    if tests.strip() and quality_problem:
        problems.append(quality_problem)
    automated = [label for label in wanted
                 if label in planned and checker(planned[label]) == "automated"]
    if automated and not command and not problem:
        problems.append(f"{', '.join(automated)} {'is' if len(automated) == 1 else 'are'} "
                        "automated, so tests.md needs a test command that runs it")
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
        "test", "tr", "true", "uname", "wc", "which"}
VERSION_FLAGS = {"--version", "-V", "-v"}
VERSION_COMMANDS = {("go", "version"), ("java", "-version"), ("javac", "-version")}
NEVER_RUN = {"sudo", "su", "doas", "pkexec"}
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


def is_version_check(name, args):
    """`node --version` and the like: a program found on the PATH, asked only for its version.
    A path such as ./script is never run, because a file in the project could do anything."""
    if len(args) != 1 or name in NEVER_RUN or not re.fullmatch(r"[A-Za-z0-9][\w.+-]*", name):
        return False
    return args[0] in VERSION_FLAGS or (name, args[0]) in VERSION_COMMANDS


def is_read_only(command):
    parts = split_command(command)
    if not parts:
        return False
    for name, *args in parts:
        if is_version_check(name, args) or (name == "command" and len(args) == 2 and args[0] == "-v"):
            continue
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


def record_method(root):
    """'git' if git can list this project's files, otherwise 'walk' through the folder."""
    try:
        inside = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=root,
                                capture_output=True, text=True, timeout=5)
        return "git" if inside.returncode == 0 and inside.stdout.strip() == "true" else "walk"
    except (OSError, subprocess.TimeoutExpired):
        return "walk"


def list_files(root, method, seconds):
    """The project's files as relative paths, from git or by walking the folder. None if unknown."""
    if method == "git":
        try:
            listing = subprocess.run(
                ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                cwd=root, capture_output=True, timeout=seconds)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if listing.returncode:
            return None
        return list(filter(None, listing.stdout.decode("utf-8", "replace").split("\0")))
    names, deadline = [], time.monotonic() + seconds
    for folder, subfolders, filenames in os.walk(root):
        subfolders[:] = [name for name in subfolders if name not in SKIP_FOLDERS]
        if time.monotonic() > deadline or len(names) > WALK_LIMIT:
            return None
        relative = Path(folder).relative_to(root)
        names += [(relative / name).as_posix() for name in filenames if name != ".DS_Store"]
    return names


def snapshot(root, seconds, method):
    """(fingerprints, slop counts, dependencies) for every project file, or None if they cannot
    be listed and read in time."""
    deadline = time.monotonic() + seconds
    names = list_files(root, method, seconds)
    if names is None:
        return None
    files, slop, dependencies = {}, {}, {}
    for name in names:
        if time.monotonic() > deadline:
            return None
        path = root / name
        try:
            if path.is_symlink():
                files[name] = "link " + os.readlink(path)
            elif path.is_file():    # not a deleted file, a submodule or a nested repository
                info = path.stat()
                if info.st_size > BIG_FILE:
                    files[name] = f"big {info.st_size} {info.st_mtime_ns}"
                    continue
                data = path.read_bytes()
                files[name] = hashlib.sha256(data).hexdigest()
                kind = scannable(name)
                if (kind or manifest(name)) and len(data) <= SCAN_LIMIT:
                    text = data.decode("utf-8", "replace")
                    counts = slop_counts(text, kind) if kind else {}
                    if counts:
                        slop[name] = counts
                    if manifest(name):
                        dependencies[name] = dependency_names(name, text)
        except OSError:
            pass                    # an unreadable file is left out of every snapshot
    return files, slop, dependencies


def record_baseline(root, feature):
    """Remember the project's files at the first acceptance, for finish to compare against.
    Returns how they were recorded: 'git', 'walk', or None if they could not be listed."""
    path = baseline_path(root)
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
        if old["feature"] == feature:   # accepted again after a change: the first record counts
            return old.get("method", "git") if old.get("files") is not None else None
    except (OSError, ValueError, KeyError, TypeError):
        pass
    method = record_method(root)
    record = snapshot(root, 20, method)
    files, slop, dependencies = record if record else (None, {}, {})
    path.write_text(json.dumps({"feature": feature, "method": method, "files": files,
                                "slop": slop, "dependencies": dependencies}), encoding="utf-8")
    return method if files is not None else None


def run_tests(root, command, what="test command"):
    """Run an accepted command in the project folder. Returns what went wrong, or None."""
    limit = int(os.environ.get("BLUEPRINT_TEST_TIMEOUT", 540))
    print(f"Running the accepted {what}: {command}", flush=True)
    try:
        result = subprocess.run(command, shell=True, executable=shutil.which("bash"), cwd=root,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, errors="replace",
                                timeout=limit)
    except subprocess.TimeoutExpired:
        return (f"the {what} did not finish within {limit} seconds. If it only needs "
                "longer, run finish with BLUEPRINT_TEST_TIMEOUT set to more seconds.")
    if result.returncode:
        tail = "\n".join(result.stdout.splitlines()[-30:])[-3000:]
        return f"the {what} failed with exit code {result.returncode}:\n{tail}"
    return None


# --- slop scan and dependencies ------------------------------------------------
# finish compares each changed file with its record from acceptance. Only an increase counts, so
# what was already in the project is never blamed on this feature.

CODE_EXT = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt",
            ".kts", ".rb", ".php", ".cs", ".swift", ".c", ".cc", ".cpp", ".h", ".hpp", ".m",
            ".scala", ".sh", ".bash", ".vue", ".svelte", ".dart", ".lua", ".ex", ".exs"}
CONFIG_EXT = {".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".properties", ".xml",
              ".tf"}
SCAN_LIMIT = 512 * 1024     # larger files are not scanned
ALLOW = "blueprint-allow"   # on a line, or the line above: intentional, and the reason is shown

SLOP = {    # name: (what it means, pattern)
    "todo": ("unfinished work", r"\b(?:TODO|FIXME|XXX|HACK)\b"),
    "placeholder": ("placeholder or not-implemented code",
                    r"\bNotImplementedError\b|\bunimplemented!\(|\btodo!\(|"
                    r"(?i:\bnot\s+(?:yet\s+)?implemented\b|\bimplement\s+(?:this|me|later)\b|"
                    r"\bplaceholder\b(?!\s*[=:\"']))"),
    "debug": ("debugging left in",
              r"\bconsole\.(?:log|debug|trace)\(|\bdebugger\b|\bbreakpoint\(\)|\bpdb\.set_trace\(|"
              r"\bbinding\.pry\b|\bvar_dump\(|\bdbg!\("),
    "swallowed": ("errors silently ignored",
                  r"^[ \t]*except\b[^\n]*:[ \t]*(?:\n[ \t]*)?pass\b|^[ \t]*except[ \t]*:|"
                  r"\bcatch\s*(?:\([^)\n]*\))?\s*\{\s*\}"),
    "suppressed": ("a warning switched off",
                   r"#\s*type:\s*ignore|#\s*noqa\b|@ts-(?:ignore|nocheck|expect-error)|"
                   r"eslint-disable|#\s*pylint:\s*disable|#\[allow\(|@SuppressWarnings|"
                   r"//\s*nolint|#\s*nosec\b"),
    "skipped": ("a test skipped",
                r"@(?:pytest\.mark\.)?skip(?:if|Unless)?\b|\bunittest\.skip|"
                r"\b(?:it|describe|test|context)\.(?:skip|only)\(|\bx(?:it|describe|test)\(|"
                r"\bt\.Skip(?:Now|f)?\(|#\[ignore\]|@Disabled\b|@Ignore\b"),
    "commented": ("commented-out code",
                  r"^[ \t]*(?:#|//)[ \t]*(?:def |class |import |from [\w.]+ import |return\b|"
                  r"(?:if|for|while)\b[^\n]*[:{][ \t]*$|const |let |var |function\b|print\(|"
                  r"console\.)"),
    "secret": ("something that looks like a secret",
               r"(?i:\b(?:api[_-]?key|secret|token|passw(?:or)?d|private[_-]?key)\b[\"']?\s*[:=]\s*"
               r"[\"'][^\"'\s]{12,}[\"'])|\bAKIA[0-9A-Z]{16}\b|-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----|"
               r"\bgh[pousr]_[A-Za-z0-9]{36}\b|\bsk-[A-Za-z0-9_-]{20,}|\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    "tests": ("tests removed",
              r"^[ \t]*(?:async\s+)?def\s+test_\w*|^func\s+Test\w*\(|"
              r"\b(?:it|test)\(\s*[\"'`]|@Test\b"),
}
SLOP_RE = re.compile("|".join(f"(?P<{name}>{pattern})" for name, (_, pattern) in SLOP.items()),
                     re.M)
TEST_FILE = re.compile(r"(?:^|/)(?:tests?|__tests__|spec)/|(?:^|/)test_[^/]*\.py$|"
                       r"_test\.(?:py|go)$|\.(?:test|spec)\.[jt]sx?$")


def scannable(name):
    """'code', 'config' (scanned for secrets only), or None."""
    path = Path(name)
    if path.name.startswith(".env"):    # the right place for secrets, not a leak
        return None
    return "code" if path.suffix in CODE_EXT else "config" if path.suffix in CONFIG_EXT else None


def slop_matches(text, kind):
    """Each finding as (name, line number, line, allowed)."""
    found = []
    for match in SLOP_RE.finditer(text):
        name = match.lastgroup
        if kind == "config" and name != "secret":
            continue
        start = text.rfind("\n", 0, match.start()) + 1
        before = text.rfind("\n", 0, max(start - 1, 0)) + 1
        end = text.find("\n", match.start())
        line = text[start:end if end >= 0 else len(text)]
        allowed = ALLOW in line or (start > 0 and ALLOW in text[before:start])
        found.append((name, text.count("\n", 0, match.start()) + 1, line.strip(), allowed))
    return found


def slop_counts(text, kind):
    counts = {}
    for name, _, _, allowed in slop_matches(text, kind):
        key = "allowed" if allowed and name != "tests" else name
        counts[key] = counts.get(key, 0) + 1
    return counts


MANIFESTS = {"package.json", "requirements.txt", "pyproject.toml", "Pipfile", "go.mod",
             "Cargo.toml", "Gemfile", "composer.json"}


def manifest(name):
    base = Path(name).name
    return base in MANIFESTS or re.fullmatch(r"requirements[\w.-]*\.txt", base) is not None


def dependency_names(name, text):
    """The packages a manifest asks for, by name, lower case. Unreadable files give none."""
    base = Path(name).name
    names = set()
    try:
        if base in ("package.json", "composer.json"):
            data = json.loads(text)
            for key in ("dependencies", "devDependencies", "peerDependencies",
                        "optionalDependencies", "require", "require-dev"):
                names.update((data.get(key) or {}).keys())
        elif base.startswith("requirements"):
            for line in text.splitlines():
                match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", line)
                if match and not line.lstrip().startswith(("#", "-")):
                    names.add(match.group(1))
        elif base in ("pyproject.toml", "Pipfile", "Cargo.toml"):
            import tomllib
            data = tomllib.loads(text)
            project = data.get("project", {})
            for item in project.get("dependencies", []) + sum(
                    project.get("optional-dependencies", {}).values(), []):
                match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", item)
                if match:
                    names.add(match.group(1))
            poetry = data.get("tool", {}).get("poetry", {})
            tables = [poetry.get("dependencies", {}), poetry.get("dev-dependencies", {}),
                      data.get("packages", {}), data.get("dev-packages", {}),
                      data.get("dependencies", {}), data.get("dev-dependencies", {}),
                      data.get("build-dependencies", {})]
            for group in poetry.get("group", {}).values():
                tables.append(group.get("dependencies", {}))
            for table in tables:
                names.update(key for key in table if key != "python")
        elif base == "go.mod":
            names.update(re.findall(r"^\s*(?:require\s+)?([\w.-]+\.[\w.-]+/[\w./-]+)\s+v", text,
                                    re.M))
        elif base == "Gemfile":
            names.update(re.findall(r"^\s*gem\s+[\"']([\w.-]+)[\"']", text, re.M))
    except Exception:    # a half-edited manifest is not a reason to crash
        return []
    return sorted(name.lower() for name in names)


def review_changes(root, feature):
    """Compare the project with its record from acceptance. Returns what finish needs to know:
    how files were recorded, unlisted changed files (None if unknown), slop findings, lines
    marked intentional, and new dependencies that are not decisions."""
    result = {"method": None, "unlisted": None, "slop": [], "allowed": [], "dependencies": [],
              "changed": [], "new_dependencies": [], "digest": None}
    try:
        baseline = json.loads(baseline_path(root).read_text(encoding="utf-8"))
        before = baseline["files"] if baseline["feature"] == feature else None
        result["method"] = baseline.get("method", "git")
    except (OSError, ValueError, KeyError, TypeError):
        return result
    if before is None:
        return result
    record = snapshot(root, 60, result["method"])
    if record is None:
        return result
    now, slop_now, deps_now = record

    changed = {name for name in now if before.get(name) != now[name]}
    deleted = [name for name in before if name not in now and not os.path.lexists(root / name)]
    if deleted and result["method"] == "git":  # deleting a file git now ignores is not a change
        ignored = subprocess.run(["git", "check-ignore", "-z", "--stdin"], cwd=root,
                                 input="\0".join(deleted).encode(), capture_output=True).stdout
        deleted = set(deleted) - set(ignored.decode("utf-8", "replace").split("\0"))
    changed.update(deleted)
    result["changed"] = sorted(changed)
    result["digest"] = code_digest(now)
    tasks = read_tasks(read_spec(root, feature, "tasks.md"))
    listed = [pattern for task in tasks for pattern in task["files"] or []]
    result["unlisted"] = sorted(name for name in changed
                                if not no_task_needed(Path(name)) and not matches(Path(name), listed))

    if "slop" in baseline:
        slop_before = baseline["slop"]
        for name in sorted(changed):
            if no_task_needed(Path(name)):
                continue
            old, new = slop_before.get(name, {}), slop_now.get(name, {})
            if name not in now:
                if old.get("tests") and TEST_FILE.search(name):
                    result["slop"].append(f"{name}: tests removed (the test file was deleted)")
                continue
            grew = [key for key in SLOP if key != "tests" and new.get(key, 0) > old.get(key, 0)]
            shrank = new.get("tests", 0) < old.get("tests", 0)
            more_allowed = new.get("allowed", 0) > old.get("allowed", 0)
            if not (grew or shrank or more_allowed):
                continue
            text = (root / name).read_text(encoding="utf-8", errors="replace")
            for key, number, line, allowed in slop_matches(text, scannable(name)):
                if allowed and more_allowed and key != "tests":
                    result["allowed"].append(f"{name}:{number}: {line[:140]}")
                elif not allowed and key in grew:
                    result["slop"].append(f"{name}:{number}: {SLOP[key][0]}: {line[:140]}")
            if shrank:
                result["slop"].append(f"{name}: tests removed ({old['tests']} before, "
                                      f"{new.get('tests', 0)} now)")

    if "dependencies" in baseline:
        decided = (section(read_spec(root, feature, "requirements.md"), "Decisions") or "").lower()
        for name, packages in sorted(deps_now.items()):
            for package in sorted(set(packages) - set(baseline["dependencies"].get(name, []))):
                result["new_dependencies"].append(f"{package} (in {name})")
                if package not in decided:
                    result["dependencies"].append(f"{package} (in {name})")
    return result


def explanations_needed(requirements):
    """Prototypes are for trying an idea, so the developer is not asked to explain them."""
    return 0 if read_scope(requirements)[0] == "Prototype" else 2


def counted(explanations):
    return [item for item in explanations if len(item["text"].split()) >= EXPLAIN_WORDS]


# --- review and pull request summary -------------------------------------------

REVIEWER = "blueprint:reviewer"
OVERRIDE = re.compile(r"\s*override review\s*:\s*(\S.*)", re.I | re.S)


def review_needed(requirements):
    """Prototypes are for trying an idea, so they are not reviewed."""
    return read_scope(requirements)[0] != "Prototype"


def code_digest(files):
    """One fingerprint for the project's code, leaving out spec files and decision records."""
    if files is None:
        return None
    code = sorted((name, value) for name, value in files.items() if not no_task_needed(Path(name)))
    return hashlib.sha256(json.dumps(code).encode()).hexdigest()


def current_digest(root):
    try:
        method = json.loads(baseline_path(root).read_text(encoding="utf-8")).get("method", "git")
    except (OSError, ValueError, AttributeError):
        method = record_method(root)
    record = snapshot(root, 20, method)
    return code_digest(record[0]) if record else None


def reviewed(event, root):
    """SubagentStop hook: record the reviewer's own verdict, which the main session cannot write."""
    state = load_state(root)
    if state is None or event.get("agent_type") != REVIEWER or not is_accepted(root, state):
        return
    report = str(event.get("last_assistant_message") or "").strip()
    verdicts = re.findall(r"Verdict:\W*(Ready|Changes needed)", report, re.I)
    verdict = verdicts[-1].capitalize() if verdicts else "Unclear"
    state["review"] = {"verdict": verdict, "digest": current_digest(root),
                       "on": time.strftime("%Y-%m-%d %H:%M"), "report": report[:6000]}
    state.pop("review_override", None)
    save_state(root, state)
    (root / "specs" / state["feature"] / "review.md").write_text(
        f"<!-- Written by Blueprint from the reviewer's report on {state['review']['on']}. "
        "Editing this file changes nothing. -->\n\n" + report + "\n", encoding="utf-8")
    print(json.dumps({"systemMessage": f"Blueprint: the reviewer's verdict is {verdict}. "
                      f"The report is in specs/{state['feature']}/review.md."}))


def override_review(root, state, reason):
    """The user overrules the reviewer. The reason goes into the pull request summary."""
    review = state.get("review") if is_accepted(root, state) else None
    if not review or review["verdict"] == "Ready":
        return tell("UserPromptSubmit", "The user tried to override the review, but there is no "
                    "review asking for changes, so nothing was recorded.",
                    "Blueprint: there is no review asking for changes, so nothing to override.")
    state["review_override"] = {"reason": reason, "on": time.strftime("%Y-%m-%d %H:%M")}
    save_state(root, state)
    tell("UserPromptSubmit", f"The user overrode the reviewer's findings, giving this reason: "
         f"\"{reason}\". It will appear in the pull request summary. Continue towards finish.",
         "Blueprint: review overridden. Your reason will appear in the pull request summary.")


def review_problem(root, state, requirements, digest):
    """Why the review does not yet allow finishing, or None."""
    if not review_needed(requirements):
        return None
    review = state.get("review")
    ask = (f"Ask the {REVIEWER} agent to review this feature, giving it only the feature name "
           f"({state['feature']}), and wait for its report.")
    if not review:
        return f"the feature has not been reviewed. {ask}"
    if digest and review.get("digest") and digest != review["digest"]:
        return f"the code changed after the last review. {ask}"
    if review["verdict"] != "Ready" and not state.get("review_override"):
        return (f"the reviewer's verdict is {review['verdict']}. Fix every Must fix item in "
                f"specs/{state['feature']}/review.md, then ask for a new review. If the user "
                "disagrees with the findings, they can type: override review: <their reason>")
    return None


def cell(text):
    return " ".join(str(text).split()).replace("|", "\\|")


def pull_request(root, feature, state, review, commands):
    """Write the pull request summary from the spec files and the checks. Nothing is invented."""
    requirements = read_spec(root, feature, "requirements.md")
    tests = read_spec(root, feature, "tests.md")
    tasks = read_spec(root, feature, "tasks.md")
    title = re.search(r"^# (.+)$", requirements, re.M)
    kind, delivery = read_scope(requirements)
    why = (section(requirements, "Why") or "").split("\n\n")[0].strip()
    planned = planned_tests(tests)
    results = section(tasks, "Results") or ""
    lines = [f"# {title.group(1).strip() if title else feature}", "", why, "",
             f"**Kind:** {kind} · **Delivery:** {delivery}", "", "## What changed", ""]
    changed = [name for name in review.get("changed", []) if not name.startswith("specs/")]
    lines += [f"- `{name}`" for name in changed] or ["- Not recorded."]
    lines += ["", "## Decisions", ""]
    for label, block in decisions(requirements):
        question = block.splitlines()[0].split(":", 1)[-1].strip()
        chosen, gives = item_value(block, "**Chosen:**"), item_value(block, "**You give up:**")
        lines.append(f"- **{label}: {question}** {chosen or ''}" + (f" Gives up: {gives}" if gives else ""))
    lines += ["", "## How it was checked", "", "| Criterion | Checked by | Result |", "|---|---|---|"]
    confirmed = set(state.get("confirmed", []))
    for label, text in criteria_texts(requirements):
        who = checker(planned.get(label, ""))
        by = ("You, confirmed" if label in confirmed else "You") if who == "you" else "Automated"
        ticked, proof = evidence(results, label)
        lines.append(f"| {label}: {cell(text)} | {by} | {cell(proof) if ticked and proof else 'Not recorded'} |")
    lines.append("")
    for what, command in commands:
        lines.append(f"- {what}: `{command}` passed." if command else f"- {what}: none was run.")
    override = state.get("review_override")
    lines += ["", "## Review", ""]
    if not review_needed(requirements):
        lines.append("Not reviewed: this is a prototype.")
    elif state.get("review"):
        lines.append(f"Verdict: {state['review']['verdict']}, on {state['review']['on']}. "
                     f"Full report: `specs/{feature}/review.md`.")
        if override:
            lines.append(f"\nThe developer overrode the review: {override['reason']}")
    for heading, items in (("Not checked by a person", list_items(section(tasks, "Not checked by you"))),
                           ("Marked intentional", review.get("allowed", [])),
                           ("New dependencies", review.get("new_dependencies", [])),
                           ("Decision records", list_items(section(tasks, "Decision records")))):
        if items:
            lines += ["", f"## {heading}", ""] + [f"- {item}" for item in items]
    explained = counted(state.get("explanations", []))
    lines += ["", "## Ownership", ""]
    lines.append(f"The developer explained the code in their own words ({len(explained)} answers, "
                 f"in `specs/{feature}/tasks.md`)." if explained else
                 "The developer was not asked to explain the code.")
    notes = list_items(section(tasks, "Owner notes"))
    lines += [""] + [f"- {item}" for item in notes] if notes else []
    lines += ["", "---", f"Planned and checked with Blueprint. Spec: `specs/{feature}/`", ""]
    path = root / "specs" / feature / "pull-request.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path.relative_to(root)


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
    # Hook messages over 10,000 characters are cut, so the two lists share what the steps leave.
    room = max(400, (8800 - len(steps) - len(now)) // 2)
    tell("SessionStart", f"""Blueprint is building '{feature}'. The user accepted this plan, so follow it.

Current task ({sum(t['done'] for t in tasks)} of {len(tasks)} done): {now}

Do NOT build these (non-goals):
{shorten(section(requirements, 'Non-goals'), room)}

Acceptance criteria:
{shorten(section(requirements, 'Acceptance criteria'), room)}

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

    match = OVERRIDE.fullmatch(text)
    if match:
        return override_review(root, state, match.group(1).strip())

    match = EXPLAIN.fullmatch(text)
    if match:
        return explain(root, state, match.group(1).strip())

    match = CHECKED.fullmatch(text)
    if match:
        return confirm(root, state, by_number(re.findall(r"AC\d+", match.group(1).upper())))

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
    method = record_baseline(root, feature)
    files = {"git": "Changed files will be checked with git.",
             "walk": "This folder has no git, so Blueprint recorded its files directly, skipping "
                     "generated folders such as node_modules.",
             None: "Blueprint could not record the project's files, so changed files will not "
                   "be checked."}[method]
    command = read_test_command(read_spec(root, feature, "tests.md"))[0]
    quality = read_quality_command(read_spec(root, feature, "tests.md"))[0]
    tell("UserPromptSubmit",
         f"The user accepted the trade-offs in specs/{feature}/. Write tasks.md first, which "
         "unlocks the code. Do not edit requirements.md or tests.md; changing them locks the "
         f"code again. Follow these steps now.\n\n{build_steps(root, feature)}",
         f"Blueprint: trade-offs accepted for {feature}. To watch progress in your browser, run: "
         f'python3 "{PLUGIN / "scripts" / "blueprint.py"}" serve. ' + (
             f"Before it can finish, Blueprint will run: {command}" if command
             else "No test command was accepted, so Blueprint will not run tests.") +
         (f" It will also run the quality command: {quality}." if quality else "") + f" {files}")


def explain(root, state, text):
    """Record the developer's own explanation of the code, in their words."""
    if not is_accepted(root, state):
        return tell("UserPromptSubmit", "The user typed an explanation, but no spec is accepted "
                    "yet, so there is nothing to explain.",
                    "Blueprint: no spec is accepted yet, so there is nothing to explain.")
    state.setdefault("explanations", []).append({"text": text, "on": date.today().isoformat()})
    save_state(root, state)
    needed = explanations_needed(read_spec(root, state["feature"], "requirements.md"))
    have = len(counted(state["explanations"]))
    short = len(text.split()) < EXPLAIN_WORDS
    status = (f"Too short to count: use at least {EXPLAIN_WORDS} words." if short
              else f"{min(have, needed)} of {needed} counted.")
    tell("UserPromptSubmit",
         f"The user explained, in their own words: \"{text}\". {status} Check it against the code. "
         "If anything is wrong or missing, say exactly what, then ask them to explain that part "
         "again with explain: ... Do not explain it for them before they try. Copy each answer "
         "you accept into tasks.md under Explained by you.",
         f"Blueprint: recorded your explanation. {status}")


def confirm(root, state, labels):
    """Record the user's own word that they checked criteria that only a person can check."""
    if not is_accepted(root, state):
        return tell("UserPromptSubmit", "The user typed a confirmation, but no spec is accepted "
                    "yet, so there is nothing to confirm.",
                    "Blueprint: no spec is accepted yet, so there is nothing to confirm.")
    yours = checked_by_you(read_spec(root, state["feature"], "tests.md"))
    recorded = [label for label in labels if label in yours]
    others = [label for label in labels if label not in yours]
    state["confirmed"] = by_number(state.get("confirmed", []) + recorded)
    save_state(root, state)
    waiting = [label for label in yours if label not in state["confirmed"]]
    note = (f" {', '.join(others)} {'is' if len(others) == 1 else 'are'} not checked by you, so "
            "nothing was recorded for it." if others else "")
    left = f" Still waiting for: {', '.join(waiting)}." if waiting else " All your checks are done."
    done = f"Recorded that you checked {', '.join(recorded)}." if recorded else "Nothing recorded."
    tell("UserPromptSubmit",
         f"The user confirmed by hand: {', '.join(recorded) or 'nothing'}.{note}{left} Record what "
         "they reported under Results, then continue.", f"Blueprint: {done}{note}{left}")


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
    tests = read_spec(root, feature, "tests.md")
    commands = [c for c in (read_quality_command(tests)[0], read_test_command(tests)[0]) if c]
    print("Ready. The user can now be asked to accept it. " + (
        "Show them these commands too, because they will run on their machine: "
        + " and ".join(commands) if commands else "Tell them that no commands will be run."))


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
    confirmed = set(state.get("confirmed", []))
    waiting = [label for label in checked_by_you(read_spec(root, feature, "tests.md"))
               if label in criteria(requirements) and label not in confirmed]
    if waiting:
        problems.append(
            f"{', '.join(waiting)} {'is' if len(waiting) == 1 else 'are'} checked by the user, who "
            "has not confirmed it yet. Give them the steps and expected result from tests.md, and "
            f"ask them to type: checked {', '.join(waiting)}")
    explained = counted(state.get("explanations", []))
    needed = explanations_needed(requirements)
    if len(explained) < needed:
        problems.append(
            f"the user has explained {len(explained)} of {needed} parts of the code in their own "
            "words. Ask them 2 or 3 specific questions about it, such as what happens step by step "
            "when it is used, what happens when something it depends on fails, and where they "
            "would look if it broke. They answer by typing explain: followed by their answer.")
    review = review_changes(root, feature)
    unlisted = review["unlisted"]
    if unlisted:
        more = f" and {len(unlisted) - 20} more" if len(unlisted) > 20 else ""
        problems.append(
            "changed since the spec was accepted, but not listed in any task: "
            f"{', '.join(unlisted[:20])}{more}. For each one, add it to the Files line of the "
            "task that needed it, or undo the change. A generated file belongs in .gitignore, "
            "which then needs listing too. If you did not change a file, ask the user; a change "
            "from elsewhere, such as a pull, goes in a ticked task of its own.")
    if review["slop"]:
        shown = review["slop"][:25]
        more = f"\n  - and {len(review['slop']) - 25} more" if len(review["slop"]) > 25 else ""
        problems.append(
            "possible slop in the changed code:\n" + "\n".join(f"  - {item}" for item in shown)
            + more + f"\n  Fix each one. Only if one is truly intentional, add {ALLOW}: <reason> "
            "on that line or the line above. The user will see every reason.")
    if review["dependencies"]:
        problems.append(
            "new dependencies that are not a decision in requirements.md: "
            f"{', '.join(review['dependencies'])}. A new package is a decision the user must "
            "accept: add a decision saying what it does, why not write it yourself, and that it "
            "really exists and is maintained, then ask them to accept again. Or remove it.")
    digest = review["digest"] or current_digest(root)
    problem = review_problem(root, state, requirements, digest)
    if problem:
        problems.append(problem)
    if problems:
        sys.exit(f"Cannot finish:\n{bullets(problems)}")
    # The slow checks come last, and only once everything else is in order.
    quality = read_quality_command(read_spec(root, feature, "tests.md"))[0]
    failure = (run_tests(root, quality, "quality command") if quality else None) or (
        run_tests(root, command) if command else None)
    if failure:
        sys.exit(f"Cannot finish: {failure}")
    summary = pull_request(root, feature, state, review,
                           [("Quality command", quality), ("Test command", command)])
    clear_state(root)
    tested = ("The test command passed." if command
              else "No test command was accepted, so no tests were run.")
    if quality:
        tested = "The quality command passed. " + tested
    files = ("Changed files were not checked, because Blueprint could not list the project's files."
             if unlisted is None else "Every changed file is listed in a task" +
             (" (checked without git)." if review["method"] == "walk" else "."))
    skipped = bullet_items(section(text, "Not checked by you"))
    unchecked = (f" Not checked by a person: {len(skipped)}, listed in tasks.md. Tell the user."
                 if skipped else "")
    allowed = ("\nMarked intentional, so tell the user each one and its reason:\n"
               + "\n".join(f"  - {item}" for item in review["allowed"])) if review["allowed"] else ""
    print(f"Finished {feature}. Every acceptance criterion has recorded evidence. {tested} {files}"
          f"{unchecked}{allowed}\nPull request summary: {summary}. Show it to the user. It can be "
          f"the pull request description, for example: gh pr create --body-file {summary}")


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
            "tasks": [], "criteria": [], "non_goals": [], "test_command": None, "unchecked": [],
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
    yours = checked_by_you(read_spec(root, feature, "tests.md"))
    data.update(
        stage=stage, feature=feature,
        test_command=read_test_command(read_spec(root, feature, "tests.md"))[0],
        non_goals=bullet_items(section(requirements, "Non-goals")),
        kind=read_scope(requirements)[0], delivery=read_scope(requirements)[1],
        tasks=[{"name": t["name"], "done": t["done"], "current": t is current,
                "files": t["files"] or [], "phase": t["phase"]} for t in tasks])
    for label, text in criteria_texts(requirements):
        ticked, proof = evidence(results, label)
        proven = ticked and bool(proof)
        data["criteria"].append({"label": label, "text": text, "proven": proven,
                                 "evidence": proof if proven else "",
                                 "by_you": label in yours,
                                 "confirmed": label in state.get("confirmed", [])})
    data["unchecked"] = bullet_items(section(tasks_text, "Not checked by you"))
    data["quality_command"] = read_quality_command(read_spec(root, feature, "tests.md"))[0]
    data["explained"] = len(counted(state.get("explanations", [])))
    data["explanations_needed"] = explanations_needed(requirements)
    data["review_needed"] = review_needed(requirements)
    data["review"] = (state.get("review") or {}).get("verdict")
    data["review_overridden"] = bool(state.get("review_override"))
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


HOOKS = {"gate": gate, "scope": scope, "remind": remind, "prompt": prompt, "reviewed": reviewed}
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
