import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "blueprint.py"
TEMPLATES = REPO / "skills" / "blueprint" / "templates"
sys.path.insert(0, str(SCRIPT.parent))
import blueprint  # noqa: E402

REQUIREMENTS = """# Export
## Scope
- **Kind:** MVP
- **Delivery:** In one go
## Why
People copy rows by hand.
## Goals
- One click export
## Non-goals
- PDF
## How it works
A button.
## Decisions
### D1: Where is the file made?
- **Chosen:** Browser
- **Why:** No server work
- **You give up:** Very large exports
- **Breaks when:** Over 100k rows
- **Rejected:** Server job, too slow to build
- **Lasting:** No, only this button uses it
## Acceptance criteria
- AC1: Clicking export downloads a CSV
- AC2: An empty table shows a message
## Risks
- Memory use
## Open questions
None
"""
TESTS = """# Tests
Test command: `true`
## AC1: Download
- **Check:** click export
- **Expect:** a CSV
- **Edge cases:** commas in a value are quoted
## AC2: Empty
- **Check:** click export on an empty table
- **Expect:** a message
- **Edge cases:** None, it is one itself
"""
TASKS = """# Tasks
Status: Building
## Tasks
- [ ] T1: Add the button (AC1)
  - Files: app.py, `src/export button.py`, ./ui/
- [ ] T2: Handle empty tables (AC2)
  - **Files:** src/*.js
## Results
- [ ] AC1:
- [ ] AC2:
## Decision records
None
## Owner notes
"""
DONE = (TASKS.replace("- [ ] T", "- [x] T").replace("- [ ] AC1:", "- [x] AC1: ran it")
        .replace("- [ ] AC2:", "- [x] AC2: saw it"))


class HookTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / ".git").mkdir()
        # Git must not find a repository above the test folder, or use this machine's settings.
        self.env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.root),
                    "GIT_CEILING_DIRECTORIES": str(self.root.parent),
                    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
        self.spec = self.root / "specs" / "export"
        self.spec.mkdir(parents=True)
        self.write("requirements.md", REQUIREMENTS)
        self.write("tests.md", TESTS)

    def write(self, name, text):
        (self.spec / name).write_text(text)

    def run_script(self, *args, event=None, **env):
        return subprocess.run([sys.executable, str(SCRIPT), *args], text=True,
                              input=json.dumps(event) if event else "", capture_output=True,
                              cwd=self.root, env={**self.env, **env})

    def hook(self, name, **event):
        result = self.run_script(name, event={"cwd": str(self.root), **event})
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def blocked(self, tool, **tool_input):
        if "file_path" in tool_input:
            tool_input["file_path"] = str(self.root / tool_input["file_path"])
        return '"deny"' in self.hook("gate", tool_name=tool, tool_input=tool_input)

    def code_locked(self):
        shell = self.blocked("Bash", command="npm test")
        self.assertEqual(shell, self.blocked("Write", file_path="app.py"))
        return shell

    def say(self, text):
        return self.hook("prompt", prompt=text)

    def accept(self):
        self.assertIn("accepted for export", self.say("I accept the trade-offs in export"))

    def build(self, tasks=TASKS):
        self.run_script("arm")
        self.accept()
        self.write("tasks.md", tasks)


class LockTest(HookTest):
    def test_nothing_happens_without_a_blueprint(self):
        self.assertFalse(self.code_locked())
        self.assertEqual(self.hook("remind"), "")
        self.assertEqual(self.say("I accept the trade-offs in export"), "")
        self.assertEqual(self.hook("scope", tool_input={"file_path": "app.py"}), "")

    def test_locked_allows_only_spec_files_and_reading(self):
        self.run_script("arm")
        self.assertTrue(self.code_locked())
        for path in ("specs/export/../../tests.md", "specs/export/app.py", "specs/tasks.md",
                     "specs/export/deep/tasks.md", "AGENTS.md"):
            self.assertTrue(self.blocked("Write", file_path=path), path)
        self.assertTrue(self.blocked("NotebookEdit", notebook_path=str(self.root / "a.ipynb")))
        self.assertTrue(self.blocked("PowerShell", command="ls"))
        for name in ("requirements.md", "tests.md", "tasks.md"):
            self.assertFalse(self.blocked("Write", file_path=f"specs/new-feature/{name}"), name)
        self.assertFalse(self.blocked("Bash", command="git log --oneline | head -5"))

    def test_symlinks_in_specs_do_not_reach_code(self):
        self.run_script("arm")
        (self.spec / "tasks.md").symlink_to(self.root / "app.py")
        self.assertTrue(self.blocked("Write", file_path="specs/export/tasks.md"))
        (self.root / "specs" / "x").symlink_to(self.root)
        self.assertTrue(self.blocked("Write", file_path="specs/x/tests.md"))

    def test_only_the_exact_sentence_accepts(self):
        self.run_script("arm")
        self.write("tasks.md", TASKS)
        for text in ("looks good", "just build it", "skip",
                     "should I say I accept the trade-offs in export?",
                     "I accept the trade-offs in other"):
            self.say(text)
            self.assertTrue(self.code_locked(), text)
        self.accept()
        self.assertFalse(self.code_locked())

    def test_tasks_must_be_ready_before_code(self):
        self.run_script("arm")
        self.accept()
        self.assertTrue(self.code_locked())
        self.assertFalse(self.blocked("Write", file_path="specs/export/tasks.md"))
        self.write("tasks.md", TASKS.replace("  - **Files:** src/*.js\n", ""))
        self.assertIn("T2 has no 'Files:' line",
                      self.hook("gate", tool_name="Write", tool_input={"file_path": "app.py"}))
        self.write("tasks.md", (TEMPLATES / "tasks.md").read_text())
        self.assertTrue(self.code_locked())
        self.write("tasks.md", TASKS)
        self.assertFalse(self.code_locked())

    def test_changing_what_was_accepted_locks_again(self):
        self.build()
        self.write("tasks.md", TASKS.replace("- [ ] T1", "- [x] T1"))
        self.assertFalse(self.code_locked())
        for name, text in (("requirements.md", REQUIREMENTS.replace("Browser", "Server")),
                           ("tests.md", TESTS.replace("a CSV", "anything"))):
            self.write(name, text)
            self.assertTrue(self.code_locked(), name)
            self.accept()
            self.assertFalse(self.code_locked(), name)
        (self.spec / "tests.md").unlink()
        self.assertTrue(self.code_locked())

    def test_state_is_protected_even_when_unlocked(self):
        self.build()
        self.assertTrue(self.blocked("Write", file_path=".blueprint/state.json"))
        self.assertTrue(self.blocked("Bash", command="rm .blueprint/state.json"))

    def test_damaged_state_stays_locked(self):
        self.run_script("arm")
        (self.root / ".blueprint/state.json").write_text("oops")
        self.assertTrue(self.code_locked())

    def test_only_the_plugins_own_check_runs_while_locked(self):
        self.run_script("arm")
        self.assertFalse(self.blocked("Bash", command=f'python3 "{SCRIPT}" check export'))
        self.assertEqual(self.run_script("check", "export").returncode, 0)
        self.assertNotEqual(self.run_script("check", "missing").returncode, 0)
        for command in (f'python3 "{SCRIPT}" finish export', "python3 blueprint.py check export",
                        f'python3 "{SCRIPT}" check export; rm a',
                        f'python3 "{SCRIPT}" check export > a.py'):
            self.assertTrue(self.blocked("Bash", command=command), command)

    def test_user_can_cancel_and_arm_keeps_progress(self):
        self.run_script("arm")
        self.assertIn("specs/export/", self.run_script("arm").stdout)
        self.accept()
        self.assertIn("ACCEPTED", self.run_script("arm").stdout)
        self.say("cancel blueprint")
        self.assertFalse((self.root / ".blueprint/state.json").exists())


class SpecTest(unittest.TestCase):
    def assert_problem(self, expected, requirements=REQUIREMENTS, tests=TESTS):
        self.assertIn(expected, "\n".join(blueprint.spec_problems(requirements, tests)))

    def test_complete_spec(self):
        self.assertEqual(blueprint.spec_problems(REQUIREMENTS, TESTS), [])

    def test_requirements(self):
        r = REQUIREMENTS
        self.assert_problem("requirements.md is missing", "")
        self.assert_problem("not answered: R1", r.replace("None\n", "- [ ] R1: Limit?\n"))
        self.assert_problem("'You give up'",
                            r.replace("- **You give up:** Very large exports\n", ""))
        self.assert_problem("Yes or No", r.replace("**Lasting:** No,", "**Lasting:** Maybe,"))
        self.assert_problem("placeholders", r.replace("A button.", "<fill: how>"))
        self.assert_problem("'Risks'", r.replace("- Memory use\n", ""))
        self.assert_problem("no acceptance criteria", r.replace("- AC", "- "))

    def test_scope(self):
        self.assertEqual(blueprint.read_scope(REQUIREMENTS), ("MVP", "In one go"))
        phases = REQUIREMENTS.replace("MVP", "change to an existing feature (the export button)")
        phases = phases.replace("In one go", "In phases, two of them")
        self.assertEqual(blueprint.read_scope(phases), ("Change to an existing feature", "In phases"))
        self.assertEqual(blueprint.spec_problems(phases, TESTS), [])
        self.assert_problem("section 'Scope'", REQUIREMENTS.replace("- **Kind:** MVP\n- **Delivery:** In one go\n", ""))
        self.assert_problem("Scope must say Kind", REQUIREMENTS.replace("MVP", "Something else"))
        self.assert_problem("Scope must say Delivery", REQUIREMENTS.replace("In one go", "Soon"))

    def test_every_criterion_needs_a_planned_test(self):
        self.assert_problem("tests.md is missing", tests="")
        self.assert_problem("how AC2 will be proven", tests=TESTS.split("## AC2")[0])
        self.assert_problem("AC1 does not say 'Expect'",
                            tests=TESTS.replace("- **Expect:** a CSV\n", ""))
        self.assert_problem("covers AC9", tests=TESTS + "## AC9: Extra\n")

    def test_the_test_command(self):
        line = "Test command: `true`\n"
        for wrong in ("", "Test command: None\n", "Test command: pytest -q\n"):
            self.assert_problem("must give the test command", tests=TESTS.replace(line, wrong))
        for right, command in (
                ("- **Test command:** `pytest -q` (from the project folder)\n", "pytest -q"),
                ("Test command: None, because `make` is not set up yet\n", None)):
            tests = TESTS.replace(line, right)
            self.assertEqual(blueprint.spec_problems(REQUIREMENTS, tests), [])
            self.assertEqual(blueprint.read_test_command(tests), (command, None))

    def test_a_field_may_hold_a_nested_list(self):
        rejected = "- **Rejected:** Server job, too slow to build\n"
        nested = REQUIREMENTS.replace(rejected, "- **Rejected:**\n  - Server job: slow\n")
        self.assertEqual(blueprint.spec_problems(nested, TESTS), [])
        self.assert_problem("'Rejected'", REQUIREMENTS.replace(rejected, "- **Rejected:**\n"))

    def test_untouched_templates_only_lack_content(self):
        problems = blueprint.spec_problems((TEMPLATES / "requirements.md").read_text(),
                                           (TEMPLATES / "tests.md").read_text())
        self.assertEqual(problems, [
            "requirements.md still has template placeholders (<fill: ...>)",
            "tests.md still has template placeholders (<fill: ...>)",
            "Scope must say Kind: Prototype, MVP, Change to an existing feature, New feature",
            "Scope must say Delivery: In phases, or In one go",
            "D1: 'Lasting' must start with Yes or No",
            blueprint.read_test_command("")[1]])

    def test_reading_tasks(self):
        text = ("## Tasks\n- [x] T1: One\n\n  Some detail.\n  - Files: a.py (new), b.py\n\n"
                "- [ ] T2: Two\n  - Files: `c d.py`\n- [ ] T3: Three\n## Results\n")
        self.assertEqual([(t["done"], t["files"]) for t in blueprint.read_tasks(text)],
                         [(True, ["a.py", "b.py"]), (False, ["c d.py"]), (False, None)])
        phased = ("## Tasks\n- [x] T0: Before any phase\n  - Files: x\n### Phase 1: CLI works\n"
                  "- [x] T1: One\n  - Files: a\n- [ ] T2: Two\n  - Files: b\n\n"
                  "### Phase 2: Docs\n\n- [ ] T3: Three\n  - Files: c\n## Results\n")
        self.assertEqual([t["phase"] for t in blueprint.read_tasks(phased)],
                         [None, "Phase 1: CLI works", "Phase 1: CLI works", "Phase 2: Docs"])


class StayOnPlanTest(HookTest):
    def warned(self, path):
        return "scope check" in self.hook("scope", tool_name="Edit",
                                          tool_input={"file_path": str(self.root / path)})

    def test_scope_follows_the_current_task(self):
        self.build()
        for path in ("app.py", "src/export button.py", "ui/deep/a.css", "specs/export/tasks.md",
                     "docs/adr/0001-x.md", "/tmp/outside.py"):
            self.assertFalse(self.warned(path), path)
        for path in ("other.py", "src/a.js", "uix/a.css"):
            self.assertTrue(self.warned(path), path)
        self.write("tasks.md", TASKS.replace("- [ ] T1", "- [x] T1"))
        self.assertFalse(self.warned("src/a.js"))
        self.assertTrue(self.warned("app.py"))
        self.write("tasks.md", DONE)
        self.assertTrue(self.warned("app.py"))

    def test_reminder(self):
        self.run_script("arm")
        self.assertIn("LOCKED", self.hook("remind"))
        self.accept()
        self.assertIn("write tasks.md", self.hook("remind"))
        self.write("tasks.md", TASKS.replace("- [ ] T1", "- [x] T1"))
        text = json.loads(self.hook("remind"))["hookSpecificOutput"]["additionalContext"]
        for part in ("1 of 2 done", "T2: Handle empty tables", "src/*.js", "- PDF",
                     "AC2: An empty table"):
            self.assertIn(part, text)
        self.assertNotIn("T1:", text)
        self.assertNotIn("Phase:", text)
        self.write("tasks.md", TASKS.replace("## Tasks\n", "## Tasks\n### Phase 1: Button\n")
                   .replace("- [ ] T2", "### Phase 2: Empty tables\n- [ ] T2").replace("- [ ] T1", "- [x] T1"))
        phased = json.loads(self.hook("remind"))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Phase: Phase 2: Empty tables. When its last task is done, stop", phased)
        self.write("tasks.md", DONE)
        self.assertIn("verification", self.hook("remind"))


    def test_build_steps_arrive_when_needed(self):
        def context(name, **event):
            return json.loads(self.hook(name, **event))["hookSpecificOutput"]["additionalContext"]

        self.assertNotIn("# Verify", self.run_script("arm").stdout)
        self.assertNotIn("# Verify", context("remind", source="clear"))
        accepted = context("prompt", prompt="I accept the trade-offs in export")
        self.assertIn("# Verify", accepted)
        self.assertIn("# Tasks template", accepted)
        self.assertNotIn("# Decision record template", accepted)
        self.assertIn(f'"{SCRIPT}" finish', accepted)
        self.assertNotIn("${CLAUDE_PLUGIN_ROOT}", accepted)
        self.write("tasks.md", TASKS)
        self.assertIn("# Verify", self.run_script("arm").stdout)
        for source, wanted in (("clear", True), ("compact", True), ("startup", True),
                               ("resume", False)):
            text = context("remind", source=source)
            self.assertEqual("# Verify" in text, wanted, source)
            self.assertIn("T1: Add the button", text)
            self.assertNotIn("# Tasks template", text)

    def test_reminder_for_a_huge_spec_stays_within_the_hook_limit(self):
        many = "".join(f"- AC{n}: something that has to be true\n" for n in range(3, 400))
        text = (REQUIREMENTS.replace("**Lasting:** No,", "**Lasting:** Yes,")
                .replace("## Risks", many + "## Risks").replace("- PDF", "- PDF\n" * 900))
        self.write("requirements.md", text)
        extra = "".join(f"## AC{n}: x\n- **Check:** x\n- **Expect:** x\n- **Edge cases:** x\n"
                        for n in range(3, 400))
        self.write("tests.md", TESTS + extra)
        self.build()
        output = self.hook("remind", source="clear")
        self.assertLess(len(output), 10000)
        self.assertIn("# Verify", output)


class FinishTest(HookTest):
    def finish_error(self):
        result = self.run_script("finish")
        self.assertNotEqual(result.returncode, 0)
        return result.stderr

    def test_needs_acceptance_tasks_and_evidence(self):
        self.run_script("arm")
        self.assertIn("not been accepted", self.finish_error())
        self.accept()
        self.assertIn("no tasks", self.finish_error())
        self.write("tasks.md", DONE.replace("- [x] T2", "- [ ] T2"))
        self.assertIn("task not done: T2", self.finish_error())
        self.write("tasks.md", DONE.replace("AC2: saw it", "AC2:"))
        self.assertIn("evidence for AC2", self.finish_error())
        self.write("tasks.md", DONE)
        self.assertEqual(self.run_script("finish").returncode, 0)
        self.assertFalse((self.root / ".blueprint/state.json").exists())

    def test_needs_a_record_for_each_lasting_decision(self):
        def listed(line):
            self.write("tasks.md", DONE.replace("## Decision records\nNone",
                                                f"## Decision records\n{line}"))

        self.write("requirements.md", REQUIREMENTS.replace("**Lasting:** No,", "**Lasting:** Yes,"))
        self.build(DONE)
        self.assertIn("no record is listed", self.finish_error())
        listed("- D1: ../outside.md")
        self.assertIn("does not exist", self.finish_error())
        listed("- D1: `docs/adr/0001-browser-export.md` (replaces nothing)")
        self.assertIn("does not exist", self.finish_error())
        record = self.root / "docs/adr/0001-browser-export.md"
        record.parent.mkdir(parents=True)
        record.write_text((TEMPLATES / "adr.md").read_text())
        errors = self.finish_error()
        self.assertIn("placeholders", errors)
        self.assertIn("does not link", errors)
        record.write_text("# 1. Export in the browser\nSpec: specs/export/requirements.md\n")
        self.assertEqual(self.run_script("finish").returncode, 0)

    def test_runs_the_accepted_test_command_last(self):
        command = "echo checking; test -e app.py"
        self.write("tests.md", TESTS.replace("`true`", f"`{command}`"))
        self.run_script("arm")
        accepted = json.loads(self.say("I accept the trade-offs in export"))
        self.assertIn(command, accepted["systemMessage"])
        self.write("tasks.md", DONE.replace("AC2: saw it", "AC2:"))
        result = self.run_script("finish")
        self.assertIn("evidence for AC2", result.stderr)
        self.assertNotIn("checking", result.stdout)         # the tests wait for the paperwork
        self.write("tasks.md", DONE)
        result = self.run_script("finish")
        self.assertIn("exit code 1:\nchecking", result.stderr)
        self.assertTrue((self.root / ".blueprint/state.json").exists())
        (self.root / "app.py").write_text("")
        result = self.run_script("finish")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("The test command passed", result.stdout)
        self.assertIn("were not checked", result.stdout)    # this folder is not a git project

    def test_a_test_command_that_hangs_is_stopped(self):
        self.write("tests.md", TESTS.replace("`true`", "`sleep 30`"))
        self.build(DONE)
        result = self.run_script("finish", BLUEPRINT_TEST_TIMEOUT="1")
        self.assertIn("did not finish within 1 seconds", result.stderr)
        self.assertTrue((self.root / ".blueprint/state.json").exists())

    def test_finishes_without_tests_when_none_were_accepted(self):
        self.write("tests.md", TESTS.replace("`true`", "None, because every check is by hand"))
        self.build(DONE)
        self.assertIn("no tests were run", self.run_script("finish").stdout)


class ChangedFilesTest(HookTest):
    """finish compares the files that changed since acceptance with the files the tasks list."""

    def setUp(self):
        super().setUp()
        (self.root / ".git").rmdir()
        self.git("init", "-q")
        for name in ("old.py", "gone.py", "junk.pyc", "x.tmp"):
            self.put(name, "before")
        (self.root / "link").symlink_to("nowhere")

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                       cwd=self.root, env=self.env, check=True, capture_output=True)

    def put(self, name, text="after"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def refused_for(self):
        """The files that finish says no task lists."""
        result = self.run_script("finish")
        self.assertNotEqual(result.returncode, 0)
        names = re.search(r"not listed in any task: (.*?)\. For each", result.stderr)
        return names.group(1).split(", ") if names else result.stderr

    def test_every_changed_file_must_be_listed(self):
        self.build(DONE)
        for name in ("app.py", "ui/deep/a.css", "src/a.js", "specs/export/notes.md",
                     "docs/adr/0001-x.md"):
            self.put(name)                                  # listed, or needs no task
        self.put("other.py")                                # new
        self.put("old.py")                                  # changed
        (self.root / "gone.py").unlink()                    # deleted
        self.assertEqual(self.refused_for(), ["gone.py", "old.py", "other.py"])
        self.git("add", "-A")
        self.git("commit", "-qm", "work")                   # committing hides nothing
        self.assertEqual(self.refused_for(), ["gone.py", "old.py", "other.py"])
        self.put("old.py", "before")
        self.put("gone.py", "before")
        (self.root / "other.py").unlink()
        result = self.run_script("finish")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Every changed file is listed", result.stdout)
        self.assertFalse((self.root / ".blueprint/baseline.json").exists())

    def test_generated_files_belong_in_gitignore(self):
        self.build(DONE.replace("Files: app.py,", "Files: app.py, .gitignore,"))
        self.put("junk.pyc")                                # rewritten
        (self.root / "x.tmp").unlink()                      # cleaned up
        self.put("new.log")
        self.assertEqual(self.refused_for(), ["junk.pyc", "new.log", "x.tmp"])
        self.put(".gitignore", "*.pyc\n*.tmp\n*.log\n")
        result = self.run_script("finish")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_first_acceptance_is_the_starting_point(self):
        self.build(DONE)
        self.put("other.py")
        self.write("requirements.md", REQUIREMENTS.replace("Browser", "Server"))
        self.accept()
        self.assertEqual(self.refused_for(), ["other.py"])
        self.say("cancel blueprint")
        self.build(DONE)                # a new blueprint starts from the files as they are now
        result = self.run_script("finish")
        self.assertEqual(result.returncode, 0, result.stderr)


class ProgressPageTest(HookTest):
    """The progress page reads Blueprint's files and changes nothing."""

    def stage(self):
        return blueprint.progress(self.root)

    def test_stages_follow_the_files(self):
        self.assertEqual(self.stage()["stage"], "idle")
        self.run_script("arm")
        planning = self.stage()
        self.assertEqual(planning["stage"], "planning")
        self.assertEqual(planning["drafts"], [{"name": "export", "has_tests": True, "missing": []}])
        self.accept()
        self.assertEqual(self.stage()["stage"], "tasks")
        self.write("tasks.md", TASKS.replace("- [ ] T1", "- [x] T1").replace("- [ ] AC1:", "- [x] AC1: ran it"))
        building = self.stage()
        self.assertEqual(building["stage"], "building")
        self.assertEqual([(t["done"], t["current"]) for t in building["tasks"]],
                         [(True, False), (False, True)])
        self.assertEqual([(c["label"], c["proven"], c["evidence"]) for c in building["criteria"]],
                         [("AC1", True, "ran it"), ("AC2", False, "")])
        self.assertEqual(building["non_goals"], ["PDF"])
        self.assertEqual(building["test_command"], "true")
        self.assertEqual((building["kind"], building["delivery"]), ("MVP", "In one go"))
        self.assertEqual([t["phase"] for t in building["tasks"]], [None, None])
        self.assertEqual(building["specs"], [{"name": "export", "status": "Building"}])
        self.write("tasks.md", DONE)
        self.assertEqual(self.stage()["stage"], "verifying")
        self.write("requirements.md", REQUIREMENTS.replace("Browser", "Server"))
        changed = self.stage()
        self.assertEqual((changed["stage"], changed["feature"]), ("reaccept", "export"))
        self.assertEqual(changed["drafts"][0]["name"], "export")

    def test_reading_changes_nothing(self):
        self.build()
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.stage()
        after = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def test_server(self):
        import http.client
        import threading
        self.write("requirements.md", REQUIREMENTS.replace("- PDF", "- PDF </script><b>x</b>"))
        self.build()
        ready = threading.Event()
        servers = []
        from http.server import ThreadingHTTPServer

        class Recorded(ThreadingHTTPServer):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                servers.append(self)
                ready.set()

        import http.server
        http.server.ThreadingHTTPServer, saved = Recorded, http.server.ThreadingHTTPServer
        self.addCleanup(setattr, http.server, "ThreadingHTTPServer", saved)
        thread = threading.Thread(target=blueprint.serve, args=(self.root, 18790), daemon=True)
        with open(os.devnull, "w") as quiet:
            sys.stdout, stdout = quiet, sys.stdout
            try:
                thread.start()
                self.assertTrue(ready.wait(5))
            finally:
                sys.stdout = stdout
        server = servers[0]
        self.addCleanup(server.shutdown)
        port = server.server_port
        self.assertEqual(server.server_address[0], "127.0.0.1")

        def get(path, host=f"127.0.0.1:{port}", method="GET"):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            connection.putrequest(method, path, skip_host=True)
            connection.putheader("Host", host)
            connection.endheaders()
            response = connection.getresponse()
            return response.status, response.read().decode()

        status, page = get("/")
        self.assertEqual(status, 200)
        self.assertNotIn("innerHTML", page)
        self.assertNotIn("</script><b>", page)           # spec text cannot close the script tag
        self.assertIn('"stage": "building"', page)       # the first view needs no extra request
        status, body = get("/status", host=f"localhost:{port}")
        self.assertEqual((status, json.loads(body)["feature"]), (200, "export"))
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        connection.request("GET", "/logo.png")
        response = connection.getresponse()
        self.assertEqual((response.status, response.getheader("Content-Type")), (200, "image/png"))
        self.assertEqual(response.read(), (REPO / ".claude-plugin/icon.png").read_bytes())
        self.assertEqual(get("/status", host=f"evil.example:{port}")[0], 403)
        self.assertEqual(get("/../../etc/passwd")[0], 404)
        self.assertEqual(get("/status", method="POST")[0], 501)


class ReadOnlyCommandTest(unittest.TestCase):
    def test_allowed(self):
        for command in ("ls -la", "cat a.py | head -20", "rg 'a|b>c' src", "grep -rn 'foo$' .",
                        'grep "a; b" x', "find . -name '*.py' 2>/dev/null", "ls 2>&1 | wc -l",
                        "git status && git diff HEAD~1", "cd src && ls"):
            self.assertTrue(blueprint.is_read_only(command), command)

    def test_refused(self):
        for command in ("", "echo x > a.py", "echo x >> a.py", "ls; rm a", "ls & rm a", "ls\nrm a",
                        "ls # '\nrm a'", "echo $(rm a)", "echo `rm a`", 'echo "$(rm a)"',
                        "ls $'\\'' ; rm a ''", "cat <(rm a)", "(rm a)", "find . -delete",
                        "find . -del\\ete", "find . {-delete,}", "find . -exec rm {} +",
                        "rg --pre ./x a", "git checkout .", "git diff --output=a.py",
                        "git -c alias.x=!rm x", "X=1 rm a", "sed -i s/a/b/ x", "tee a.py",
                        "python3 x.py", "cat a >/dev/nullx", "echo 'unclosed"):
            self.assertFalse(blueprint.is_read_only(command), command)


if __name__ == "__main__":
    unittest.main()
