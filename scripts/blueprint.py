#!/usr/bin/env python3
"""Blueprint's lock: no code changes until the user accepts the spec's trade-offs.

  arm      run when the skill loads; locks the project, or reports current progress
  gate     PreToolUse hook; blocks edits and non-read-only commands while locked
  check    run by Claude before asking for acceptance; reports what the spec still lacks
  prompt   UserPromptSubmit hook; the only place acceptance or cancellation happens
  finish   run by Claude after verification; closes the blueprint

This stops an assistant from drifting into code early. It is not a security sandbox.
"""
import hashlib
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

MARKER = "<!-- blueprint:progress -->"
SECTIONS = ["Why", "Goals", "Non-goals", "How it works", "Decisions",
            "Acceptance criteria", "Risks", "Open questions"]
DECISION_FIELDS = ["Chosen", "Why", "You give up", "Breaks when", "Rejected", "Lasting"]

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


def spec_path(root, feature):
    return root / "specs" / f"{feature}.md"


# --- reading a spec ----------------------------------------------------------

def split_spec(text):
    contract, _, progress = text.partition(MARKER)
    return contract, progress


def contract_hash(text):
    return hashlib.sha256(split_spec(text)[0].strip().encode()).hexdigest()


def section(text, name):
    match = re.search(rf"^## {re.escape(name)}[ \t]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    return match.group(1).strip() if match else None


def criteria(contract):
    return re.findall(r"^- (AC\d+):", section(contract, "Acceptance criteria") or "", re.M)


def decisions(contract):
    """Each decision as (label, text), such as ("D1", "D1: ...")."""
    blocks = re.split(r"^### (?=D\d+)", section(contract, "Decisions") or "", flags=re.M)[1:]
    return [(re.match(r"D\d+", block).group(), block) for block in blocks]


def lasting(block):
    """True or False from the decision's Lasting line, or None if it says neither."""
    match = re.search(r"^- \*\*Lasting:\*\*[ \t]*(yes|no)\b", block, re.M | re.I)
    return match.group(1).lower() == "yes" if match else None


def record_problems(root, feature, contract, progress):
    """Lasting decisions that do not have a finished decision record (ADR)."""
    problems = []
    for label, block in decisions(contract):
        if not lasting(block):
            continue
        match = re.search(rf"^- {label}:[ \t]*(\S+\.md)\b",
                          section(progress, "Decision records") or "", re.M)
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
        if f"specs/{feature}.md" not in record:
            problems.append(f"{label}: {match.group(1)} does not link to specs/{feature}.md")
    return problems


def spec_problems(text):
    """Reasons this spec is not ready to be accepted."""
    contract, _ = split_spec(text)
    problems = []
    if MARKER not in text:
        problems.append(f"the line {MARKER} is missing")
    for name in SECTIONS:
        if not section(contract, name):
            problems.append(f"section '{name}' is missing or empty")
    if "<fill:" in contract:
        problems.append("template placeholders (<fill: ...>) are still there")

    if not decisions(contract):
        problems.append("no decisions are recorded (### D1: ...)")
    for label, block in decisions(contract):
        for field in DECISION_FIELDS:
            if not re.search(rf"^- \*\*{field}:\*\*(?:[ \t]*|[ \t]*\n+[ \t]+)\S", block, re.M):
                problems.append(f"{label} does not say '{field}'")
            elif field == "Lasting" and lasting(block) is None:
                problems.append(f"{label}: 'Lasting' must start with Yes or No")

    if not criteria(contract):
        problems.append("no acceptance criteria are recorded (- AC1: ...)")
    for item in re.findall(r"^- \[ \] *(.*)", section(contract, "Open questions") or "", re.M):
        problems.append(f"open question not answered: {item}")
    return problems


def is_unlocked(root, state):
    """Accepted, and the accepted part of the spec has not changed since."""
    if state.get("status") != "accepted":
        return False
    try:
        text = spec_path(root, state["feature"]).read_text(encoding="utf-8")
    except (OSError, KeyError):
        return False
    return contract_hash(text) == state.get("hash")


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


# --- commands ----------------------------------------------------------------

def deny(reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}))


def tell(context, to_user):
    print(json.dumps({
        "systemMessage": to_user,
        "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": context},
    }))


def gate(event, root):
    state = load_state(root)
    if state is None:
        return
    tool, args = event.get("tool_name", ""), event.get("tool_input") or {}
    is_file_tool = "file_path" in args or "notebook_path" in args

    if is_file_tool:
        target = Path(args.get("file_path") or args.get("notebook_path"))
        target = Path(os.path.realpath(root / target))
        if target.is_relative_to(root / ".blueprint"):
            return deny("Blueprint: its state is changed only by the user's own messages.")
    elif ".blueprint/" in args.get("command", ""):
        return deny("Blueprint: its state is changed only by the user's own messages.")

    if is_unlocked(root, state):
        return
    if is_file_tool:
        if target.parent == root / "specs" and target.suffix == ".md":
            return
    elif tool in ("Bash", "Monitor"):
        command = args.get("command", "")
        if is_read_only(command) or is_spec_check(command):
            return

    why = "the user has not accepted the trade-offs yet"
    if state.get("status") == "accepted":
        why = "the accepted part of the spec changed, so the user must accept it again"
    deny(f"Blueprint: code is locked because {why}. You may read, run simple one-line read-only "
         "commands (ls, cat, grep, git log...), and write specs/<feature>.md. Do not look for a "
         "way around this. Continue the questions, or show the trade-offs and ask the user to "
         "type: I accept the trade-offs in <feature>")


def prompt(event, root):
    text = event.get("prompt") or event.get("user_prompt") or ""
    state = load_state(root)
    if state is None:
        return

    if CANCEL.fullmatch(text):
        state_path(root).unlink()
        return tell("The user cancelled the blueprint. Do not build the feature. Keep the spec "
                    "file and set its Status line to Cancelled.",
                    "Blueprint cancelled. The lock is off and the spec file is kept.")

    match = ACCEPT.fullmatch(text)
    if not match:
        return
    feature = match.group(1).lower()
    try:
        spec = spec_path(root, feature).read_text(encoding="utf-8")
    except OSError:
        return tell(f"NOT accepted: specs/{feature}.md does not exist. Code is still locked.",
                    f"Blueprint: specs/{feature}.md does not exist. Code is still locked.")
    problems = spec_problems(spec)
    if problems:
        listed = "\n".join(f"- {p}" for p in problems)
        return tell(f"NOT accepted. Code is still locked. Fix these with the user:\n{listed}",
                    f"Blueprint: the spec is not ready, so code is still locked.\n{listed}")
    save_state(root, {"status": "accepted", "feature": feature, "hash": contract_hash(spec),
                      "accepted_on": date.today().isoformat()})
    tell(f"The user accepted the trade-offs in specs/{feature}.md. Code is unlocked. Go to the "
         "Build step. Edit only below the progress marker; changing anything above it locks "
         "the code again.",
         f"Blueprint: trade-offs accepted for {feature}. Code is unlocked.")


def arm(root):
    state = load_state(root)
    if state is None:
        save_state(root, {"status": "locked"})
        print("Code is now LOCKED. This is a new blueprint. Start at step 1.")
    elif is_unlocked(root, state):
        print(f"specs/{state['feature']}.md is already accepted and code is UNLOCKED. Read it and "
              "continue at the Build step. A different feature must wait until this one is "
              "finished, or the user types: cancel blueprint")
    else:
        print("A blueprint is already in progress and code is LOCKED. Look in specs/ for the "
              "draft and continue from where it stopped.")


def check(root, feature):
    try:
        problems = spec_problems(spec_path(root, feature).read_text(encoding="utf-8"))
    except OSError:
        sys.exit(f"specs/{feature}.md does not exist.")
    if problems:
        sys.exit("Not ready to be accepted:\n" + "\n".join(f"- {p}" for p in problems))
    print("Ready. The user can now be asked to accept it.")


def finish(root):
    state = load_state(root)
    if state is None:
        sys.exit("No blueprint is running.")
    if not is_unlocked(root, state):
        sys.exit("Cannot finish: the current spec has not been accepted.")
    contract, progress = split_spec(
        spec_path(root, state["feature"]).read_text(encoding="utf-8"))
    missing = [ac for ac in criteria(contract)
               if not re.search(rf"^- \[x\] {ac}:[ \t]*\S", progress, re.M | re.I)]
    if missing:
        sys.exit("Cannot finish: no passing evidence recorded for " + ", ".join(missing))
    problems = record_problems(root, state["feature"], contract, progress)
    if problems:
        sys.exit("Cannot finish:\n" + "\n".join(f"- {p}" for p in problems))
    state_path(root).unlink()
    print(f"Finished {state['feature']}. Every acceptance criterion has recorded evidence.")


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command in ("gate", "prompt"):
        event = json.load(sys.stdin)
        root = find_root(os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or ".")
        (gate if command == "gate" else prompt)(event, root)
    elif command == "check" and len(sys.argv) == 3:
        check(find_root(os.environ.get("CLAUDE_PROJECT_DIR") or "."), sys.argv[2])
    elif command in ("arm", "finish"):
        root = find_root(os.environ.get("CLAUDE_PROJECT_DIR") or ".")
        (arm if command == "arm" else finish)(root)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:  # exit code 2 blocks the action, so a crash never unlocks code
        print(f"Blueprint error: {error!r}", file=sys.stderr)
        sys.exit(2)
