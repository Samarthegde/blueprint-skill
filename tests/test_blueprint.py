import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "blueprint.py"
sys.path.insert(0, str(SCRIPT.parent))
import blueprint  # noqa: E402

SPEC = """# Export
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
<!-- blueprint:progress -->
Status: Draft
## Verification
- [ ] AC1:
- [ ] AC2:
"""


class LockTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / ".git").mkdir()
        (self.root / "specs").mkdir()
        self.spec = self.root / "specs" / "export.md"
        self.spec.write_text(SPEC)

    def run_script(self, command, event=None):
        return subprocess.run([sys.executable, str(SCRIPT), command], text=True,
                              input=json.dumps(event) if event else "", capture_output=True,
                              cwd=self.root,
                              env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)})

    def blocked(self, tool, **tool_input):
        result = self.run_script("gate", {"tool_name": tool, "tool_input": tool_input})
        self.assertEqual(result.returncode, 0, result.stderr)
        return '"deny"' in result.stdout

    def say(self, text):
        return self.run_script("prompt", {"prompt": text}).stdout

    def accept(self):
        self.assertIn("Code is unlocked", self.say("I accept the trade-offs in export"))

    def test_nothing_is_blocked_without_a_blueprint(self):
        self.assertFalse(self.blocked("Write", file_path=str(self.root / "app.py")))
        self.assertFalse(self.blocked("Bash", command="npm test"))

    def test_locked_allows_only_specs_and_reading(self):
        self.run_script("arm")
        self.assertTrue(self.blocked("Write", file_path=str(self.root / "app.py")))
        self.assertTrue(self.blocked("Edit", file_path=str(self.root / "specs/../app.md")))
        self.assertTrue(self.blocked("NotebookEdit", notebook_path=str(self.root / "a.ipynb")))
        self.assertTrue(self.blocked("Bash", command="npm install"))
        self.assertTrue(self.blocked("PowerShell", command="ls"))
        self.assertFalse(self.blocked("Write", file_path=str(self.spec)))
        self.assertFalse(self.blocked("Bash", command="git log --oneline | head -5"))

    def test_symlink_in_specs_does_not_reach_code(self):
        self.run_script("arm")
        (self.root / "specs" / "x.md").symlink_to(self.root / "app.py")
        self.assertTrue(self.blocked("Write", file_path=str(self.root / "specs/x.md")))

    def test_only_the_exact_sentence_unlocks(self):
        self.run_script("arm")
        for text in ("looks good", "just build it", "skip",
                     "should I say I accept the trade-offs in export?"):
            self.say(text)
            self.assertTrue(self.blocked("Bash", command="npm test"), text)
        self.accept()
        self.assertFalse(self.blocked("Bash", command="npm test"))
        self.assertFalse(self.blocked("Write", file_path=str(self.root / "app.py")))

    def test_incomplete_specs_are_refused(self):
        cases = {
            "open question": SPEC.replace("None\n", "- [ ] R1: What is the limit?\n"),
            "You give up": SPEC.replace("- **You give up:** Very large exports\n", ""),
            "Yes or No": SPEC.replace("**Lasting:** No,", "**Lasting:** Maybe,"),
            "placeholders": SPEC.replace("A button.", "<fill: how>"),
            "'Risks'": SPEC.replace("- Memory use\n", ""),
            "acceptance criteria": SPEC.replace("- AC1:", "- ").replace("- AC2:", "- "),
        }
        self.run_script("arm")
        for expected, text in cases.items():
            self.spec.write_text(text)
            self.assertIn(expected, self.say("I accept the trade-offs in export"))
            self.assertTrue(self.blocked("Bash", command="npm test"), expected)

    def test_a_field_may_hold_a_nested_list(self):
        rejected = "- **Rejected:** Server job, too slow to build\n"
        nested = SPEC.replace(rejected, "- **Rejected:**\n  - Server job: too slow to build\n")
        self.assertEqual(blueprint.spec_problems(nested), [])
        empty = SPEC.replace(rejected, "- **Rejected:**\n")
        self.assertEqual(blueprint.spec_problems(empty), ["D1 does not say 'Rejected'"])

    def test_only_the_plugins_own_check_runs_while_locked(self):
        self.run_script("arm")
        self.assertFalse(self.blocked("Bash", command=f'python3 "{SCRIPT}" check export'))
        for command in (f'python3 "{SCRIPT}" finish export', "python3 blueprint.py check export",
                        f'python3 "{SCRIPT}" check export; rm a',
                        f'python3 "{SCRIPT}" check export > a.py'):
            self.assertTrue(self.blocked("Bash", command=command), command)

    def test_untouched_template_is_refused(self):
        template = (REPO / "skills/blueprint/templates/spec.md").read_text()
        problems = blueprint.spec_problems(template)
        self.assertEqual(problems, ["template placeholders (<fill: ...>) are still there",
                                    "D1: 'Lasting' must start with Yes or No"])

    def test_changing_the_accepted_part_locks_again(self):
        self.run_script("arm")
        self.accept()
        self.spec.write_text(SPEC.replace("Status: Draft", "Status: Building"))
        self.assertFalse(self.blocked("Bash", command="npm test"))
        self.spec.write_text(SPEC.replace("Browser", "Server"))
        self.assertTrue(self.blocked("Bash", command="npm test"))
        self.accept()

    def test_state_is_protected_even_when_unlocked(self):
        self.run_script("arm")
        self.accept()
        self.assertTrue(self.blocked("Write", file_path=str(self.root / ".blueprint/state.json")))
        self.assertTrue(self.blocked("Bash", command="rm .blueprint/state.json"))

    def test_damaged_state_stays_locked(self):
        self.run_script("arm")
        (self.root / ".blueprint/state.json").write_text("oops")
        self.assertTrue(self.blocked("Bash", command="npm test"))

    def test_finish_needs_evidence(self):
        self.run_script("arm")
        self.assertNotEqual(self.run_script("finish").returncode, 0)
        self.accept()
        self.spec.write_text(SPEC.replace("- [ ] AC1:", "- [x] AC1: ran it")
                             .replace("- [ ] AC2:", "- [x] AC2:"))
        self.assertIn("AC2", self.run_script("finish").stderr)
        self.spec.write_text(SPEC.replace("- [ ] AC1:", "- [x] AC1: ran it")
                             .replace("- [ ] AC2:", "- [x] AC2: saw it"))
        self.assertEqual(self.run_script("finish").returncode, 0)
        self.assertFalse((self.root / ".blueprint/state.json").exists())

    def test_finish_needs_a_record_for_each_lasting_decision(self):
        def write(listed):
            self.spec.write_text(
                SPEC.replace("**Lasting:** No,", "**Lasting:** Yes,")
                .replace("- [ ] AC1:", "- [x] AC1: ran it")
                .replace("- [ ] AC2:", "- [x] AC2: saw it")
                + f"## Decision records\n{listed}\n## Owner notes\n")

        self.run_script("arm")
        write("None")
        self.accept()
        self.assertIn("no record is listed", self.run_script("finish").stderr)
        write("- D1: ../outside.md")
        self.assertIn("does not exist", self.run_script("finish").stderr)
        write("- D1: docs/adr/0001-browser-export.md")
        self.assertIn("does not exist", self.run_script("finish").stderr)
        record = self.root / "docs/adr/0001-browser-export.md"
        record.parent.mkdir(parents=True)
        record.write_text((REPO / "skills/blueprint/templates/adr.md").read_text())
        errors = self.run_script("finish").stderr
        self.assertIn("placeholders", errors)
        self.assertIn("does not link", errors)
        write("- D1: docs/adr/0001-browser-export.md (replaces nothing)")
        record.write_text("# 1. Export in the browser\nSpec: specs/export.md\n")
        self.assertEqual(self.run_script("finish").returncode, 0)

    def test_user_can_cancel_and_arm_keeps_progress(self):
        self.run_script("arm")
        self.accept()
        self.assertIn("UNLOCKED", self.run_script("arm").stdout)
        self.say("cancel blueprint")
        self.assertFalse((self.root / ".blueprint/state.json").exists())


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
