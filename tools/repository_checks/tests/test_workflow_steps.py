import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from itertools import takewhile
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[3] / ".github" / "workflows"


def run_block(file: str, step: str) -> str:
    """Read the named shell block from a workflow or composite action."""
    workflow = (WORKFLOWS / file).read_text(encoding="utf-8")
    block = workflow.split(f"- name: {step}\n", 1)[1].split("run: |\n", 1)[1]

    # WHY: Workflow and composite steps have different indentation. A blank line
    # inside a literal block must not truncate the script being tested.
    # https://yaml.org/spec/1.2.2/#8111-block-indentation-indicator
    indent = " " * (len(block) - len(block.lstrip(" ")))
    lines = takewhile(lambda line: not line.strip() or line.startswith(indent), block.splitlines())
    return textwrap.dedent("\n".join(lines))


@unittest.skipUnless(shutil.which("bash"), "Bash is required by the tested steps.")
class WorkflowStepsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.checkout = self.root / "repository"
        self.checkout.mkdir()
        self.calls = self.root / "calls"
        self.env = {**os.environ, "PATH": f"{self.root}{os.pathsep}{os.environ['PATH']}", "CALLS": str(self.calls)}

    def stub(self, command: str, script: str) -> None:
        path = self.root / command
        path.write_text(f"#!/bin/bash\n{script}", encoding="utf-8")
        path.chmod(0o755)

    def run_step(self, workflow: str, step: str, *, cwd: Path | None = None,
                 **environment: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", "-e", "-c", run_block(workflow, step)], cwd=cwd or self.checkout,
                              env={**self.env, **environment}, capture_output=True, text=True, timeout=15, check=False)

    def test_download_rejects_dangling_links_at_every_destination(self):
        # Arrange
        # WHY: The Bash file test -e follows a symlink and returns false when its target is missing.
        # Exercise the actual guard before either download or the final move can run.
        # https://www.gnu.org/software/bash/manual/html_node/Bash-Conditional-Expressions.html
        action = "../actions/download-artifact/action.yml"
        step = "Require one selector and a fresh destination"

        for suffix in (None, "", ".first", ".retry"):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as directory:
                destination = Path(directory) / "packages"
                if suffix is not None:
                    Path(f"{destination}{suffix}").symlink_to("missing")

                # Act
                result = self.run_step(action, step, NAME="packages", PATTERN="", DESTINATION=str(destination))

                # Assert
                self.assertEqual(0 if suffix is None else 1, result.returncode, result.stdout + result.stderr)
                if suffix is not None:
                    self.assertIn("Artifact destination already exists.", result.stdout)

    def test_assignment_distinguishes_ineligible_author_from_failed_request(self):
        # Arrange
        self.stub("gh", textwrap.dedent("""\
            if [[ "$*" == *'-X POST'* ]]; then
              echo POST > "$CALLS"
              exit 0
            fi
            case "$RESPONSE" in
              204) printf 'HTTP/2.0 204 No Content\\n';;
              404|503) printf 'HTTP/2.0 %s\\n' "$RESPONSE"; exit 1;;
              transport) exit 1;;
            esac
            """))

        for status, expected, should_assign in (("204", 0, True), ("404", 0, False), ("503", 1, False),
                                                ("transport", 1, False)):
            with self.subTest(status=status):
                self.calls.unlink(missing_ok=True)

                # Act
                result = self.run_step("pr-assign.yml", "Assign the author", RESPONSE=status, AUTHOR="example",
                                       NUMBER="7", GITHUB_REPOSITORY="owner/repo")

                # Assert
                self.assertEqual(expected, result.returncode, result.stdout + result.stderr)
                self.assertEqual(should_assign, self.calls.exists())
