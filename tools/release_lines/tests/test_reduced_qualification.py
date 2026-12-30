"""PR attestations, protected gates and the release predicate across real Git trees."""

import contextlib
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs

from tools.change_scope.tests.test_scope import POLICY, Repository, git
from tools.release_lines import attestation, coordinator, qualification
from tools.release_lines.__main__ import main
from tools.release_lines.github import GitHubError
from tools.release_lines.tests.test_qualification import trx

REPOSITORY = "doka-labs/Example"
LINE = "refs/heads/main"
CI = ".github/workflows/ci.yml"
REQUIRED = "required / Required"
GATE = {"name": REQUIRED, "kind": "protected-check", "workflow": CI}
RELEASE = {"repository": REPOSITORY, "release": {"packages": []},
           "qualification": {"gates": [GATE], "testResults": {"skips": []}}}


class Qualifications:
    """Stand in for GitHub's listings and gh verification, keyed by subject and predicate type."""

    def __init__(self):
        self.items = {}

    def add(self, tree, scope, run, base, base_sha, *, attempt=1):
        kind = attestation.PR_REDUCED if scope == "reduced" else attestation.PR_QUALIFICATION
        predicate = {"schemaVersion": 2 if scope == "reduced" else 1, "scope": scope, "tree": tree,
                     "repository": REPOSITORY, "baseRef": LINE, "workflow": CI, "baseTree": base, "baseSha": base_sha,
                     "gates": [{"name": REQUIRED, "conclusion": "success"}]}
        self.record(kind, predicate, run, attempt=attempt)
        return predicate

    def record(self, kind, predicate, run, *, attempt=1):
        digest = hashlib.sha256((predicate["tree"] + "\n").encode("ascii")).hexdigest()
        self.items.setdefault((digest, kind), []).append({"predicate": predicate, "runId": run, "attempt": attempt})

    def request(self, route):
        if "/jobs?" in route:
            return {"total_count": 2, "jobs": [
                {"id": 1, "name": REQUIRED, "status": "completed", "conclusion": "success"},
                {"id": 2, "name": "conformance / Conformance", "status": "completed", "conclusion": "failure"}]}

        path, query = route.split("?")
        key = path.split("sha256:")[1], parse_qs(query)["predicate_type"][0]
        return {"attestations": self.items.get(key, [])}

    def verify(self, subject, repository, kind):
        return self.items[hashlib.sha256(subject.read_bytes()).hexdigest(), kind]


class ReducedQualificationTests(unittest.TestCase):
    def setUp(self):
        self.api = Qualifications()
        output = tempfile.TemporaryDirectory()
        self.addCleanup(output.cleanup)
        self.output = Path(output.name)

    def prepare(self, root, base, head, run, fields):
        event = {"pull_request": {"number": run, "base": {"ref": "main", "sha": base},
                                  "head": {"sha": head}, **fields}}
        number = event["pull_request"]["number"]
        event_file = self.output / "event.json"
        event_file.write_text(json.dumps(event), encoding="ascii")

        outputs = self.output / f"outputs-{run}"
        environment = {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_EVENT_PATH": str(event_file),
                       "GITHUB_REPOSITORY": REPOSITORY, "GITHUB_SHA": head, "GITHUB_RUN_ID": str(run),
                       "GITHUB_WORKFLOW_REF": f"{REPOSITORY}/{CI}@refs/pull/{number}/merge",
                       "GITHUB_OUTPUT": str(outputs)}

        with patch.dict(os.environ, environment, clear=True), \
                patch("tools.release_lines.__main__.GitHub", return_value=self.api), \
                patch.object(coordinator, "observe_pull_request_authority", return_value={"policy": RELEASE}), \
                patch.object(qualification.policies, "check_pr_base"):
            code = main(["pr-qualification", "--root", str(root), "--output", str(self.output)])

        return code, outputs

    def assert_prepared(self, code, outputs):
        self.assertEqual(0, code)
        files = dict(line.split("=", 1) for line in outputs.read_text().splitlines())
        predicate = json.loads(Path(files["predicate"]).read_bytes())
        self.assertEqual(predicate["tree"] + "\n", Path(files["subject"]).read_text())

        return files["predicate-type"], predicate

    def attest(self, root, base, head, run):
        code, outputs = self.prepare(root, base, head, run, {"draft": False})
        kind, predicate = self.assert_prepared(code, outputs)
        self.api.record(kind, predicate, run)

        return predicate

    def documentation_change(self):
        repo = Repository()
        self.addCleanup(repo.close)
        repo.write("docs/guide.md", "New guide")

        return repo, repo.commit()

    def test_drafts_and_invalid_flags_leave_no_signing_inputs(self):
        # WHY: Numeric zero compares equal to False and empty values are falsy.
        # Only the JSON boolean false proves readiness for signing.
        # https://docs.python.org/3/library/stdtypes.html#truth-value-testing
        # docs/workflows/pull-requests.md#pr-attestation
        for fields in ({"draft": True}, {}, {"draft": None}, {"draft": 0}, {"draft": "false"}, {"draft": []}):
            with self.subTest(fields=fields):
                # Arrange
                repo, head = self.documentation_change()

                # Act
                with contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(output):
                    code, outputs = self.prepare(repo.root, repo.base, head, 7, fields)

                # Assert
                self.assertEqual(1, code)
                self.assertIn("pull_request.draft", output.getvalue())
                self.assertFalse(outputs.exists())
                self.assertEqual(["event.json"], [path.name for path in self.output.iterdir()])

    def test_ready_after_draft_qualifies_the_same_commit_in_a_new_run(self):
        # WHY: A ready transition can start a second run without a push. Keep the PR,
        # successful gate and tested tree identical across the two events.
        # https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request
        # Arrange
        repo, head = self.documentation_change()

        # Act
        with contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(output):
            rejected, draft = self.prepare(repo.root, repo.base, head, 7, {"draft": True})
            accepted, ready = self.prepare(repo.root, repo.base, head, 8, {"number": 7, "draft": False})

        # Assert
        self.assertEqual(1, rejected)
        self.assertFalse(draft.exists())

        kind, predicate = self.assert_prepared(accepted, ready)
        self.assertEqual(attestation.PR_QUALIFICATION, kind)
        self.assertEqual(7, predicate["pullRequest"])
        self.assertEqual((head, "docs", 1), (predicate["headSha"], predicate["scope"], predicate["schemaVersion"]))

    def test_scoped_pr_outputs_feed_a_mixed_chain_and_the_release_predicate(self):
        # Arrange
        repo = Repository()
        self.addCleanup(repo.close)
        commits = [repo.base]
        predicates = []

        changes = [(".github/change-scope.json", json.dumps({**POLICY, "reduced": ["eng/report/*.py"]})),
                   ("eng/report/page.py", "style = 'blue'"), ("docs/guide.md", "New guide"),
                   ("eng/report/page.py", "style = 'red'"), ("docs/testing.md", "New guide")]
        for run, (file, content) in zip((50, 20, 40, 10, 30), changes, strict=True):
            repo.write(file, content)
            commits.append(repo.commit())
            predicates.append(self.attest(repo.root, commits[-2], commits[-1], run))

        # WHY: Squash merges need the tested tree, not the temporary merge commit's SHA.
        # https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request
        merged = repo.commit()
        env = {"GITHUB_REPOSITORY": REPOSITORY, "GITHUB_REF": LINE, "GITHUB_SHA": merged,
               "GITHUB_RUN_ID": "6", "GITHUB_RUN_ATTEMPT": "1"}
        authority = {"policy": RELEASE, "commit": merged}
        projects = {"App.Tests": "tests/App.Tests/App.Tests.csproj"}
        (self.output / "current.trx").write_text(trx([("App.Tests", "Passed", None)]), encoding="utf-8")

        # Act
        with patch.object(coordinator, "observe_authority", return_value=authority), \
                patch.object(qualification.policies, "freeze_line", return_value={}), \
                patch.object(qualification, "test_projects", return_value=projects), \
                patch.object(qualification, "require_package_validation", return_value=[]):
            qualification.qualify(self.api, env, repo.root, version="1.2.3", qualification_only=False,
                                  trx_dir=self.output, output=self.output, package_dir=self.output,
                                  verify=self.api.verify)

        result = json.loads((self.output / "qualification.json").read_bytes())
        gate = result["gates"][0]

        # Assert
        self.assertNotEqual(commits[-1], merged)
        self.assertEqual(merged, result["commit"])
        self.assertEqual(1, result["tests"][0]["passed"])
        self.assertEqual(git(repo.root, "rev-parse", "HEAD^{tree}"), result["tree"])
        self.assertEqual(["full", "reduced", "docs", "reduced", "docs"], [p["scope"] for p in predicates])
        self.assertEqual([1, 2, 1, 2, 1], [p["schemaVersion"] for p in predicates])
        self.assertEqual((predicates[0]["tree"], 50), (gate["tree"], gate["runId"]))
        self.assertEqual([predicates[4]["tree"], predicates[2]["tree"]], gate["documentationTrees"])
        self.assertEqual([{"tree": p["tree"], "scope": p["scope"]} for p in predicates[:0:-1]],
                         gate["qualificationSteps"])

    def gates(self, commit, root):
        return qualification.protected_gates(root, REPOSITORY, commit, LINE, RELEASE,
                                             api=self.api, verify=self.api.verify)

    def test_release_recomputes_task_inputs_even_if_a_pr_claimed_reduced(self):
        for task in ('<ReadLinesFromFile File="../../eng/report/$(Script).py" />',
                     '<Exec Command="python3 %22../../eng/report/render.py%22" />'):
            with self.subTest(task=task):
                # Arrange
                repo = Repository({**POLICY, "reduced": ["eng/report/*.py"]})
                self.addCleanup(repo.close)
                self.api = Qualifications()
                repo.write("src/Core/Core.csproj", "<Project><PropertyGroup><Script>render</Script>"
                           f'</PropertyGroup><Target Name="Build">{task}</Target></Project>')
                repo.write("eng/report/render.py", "# Before")
                base = repo.commit()
                original = self.attest(repo.root, repo.base, base, 1)
                repo.write("eng/report/render.py", "# After")
                head = repo.commit()

                # Act
                change = self.attest(repo.root, base, head, 2)
                gate = self.gates(head, repo.root)[0]

                # WHY: Keep the same trees and valid gates. Only the incorrect scope should
                # invalidate the chain. docs/predicates/pr-qualification-v2.md
                self.api = Qualifications()
                self.api.record(attestation.PR_QUALIFICATION, original, 1)
                self.api.add(change["tree"], "reduced", 2, original["tree"], base)
                with self.assertRaises(qualification.QualificationError) as raised:
                    self.gates(head, repo.root)

                # Assert
                self.assertEqual(("full", 1, 2), (change["scope"], change["schemaVersion"], gate["runId"]))
                self.assertIn("attested as reduced but classified as full", str(raised.exception))

    def test_new_merge_tree_cannot_use_the_previous_pr_result(self):
        # Arrange
        repo = Repository({**POLICY, "reduced": ["eng/report/*.py"]})
        self.addCleanup(repo.close)
        repo.write("eng/report/page.py", "style = 'blue'")
        original = repo.commit()
        self.attest(repo.root, repo.base, original, 1)
        repo.write("src/Core/Code.cs", "class Changed {}")
        commit = repo.commit()
        updated = qualification.git_tree(repo.root, commit)

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            self.gates(commit, repo.root)

        # Assert
        self.assertIn(f"No pull request into {LINE} qualified tree {updated}", str(raised.exception))

    def test_revert_before_and_after_merge_follows_commits_even_when_run_ids_decrease(self):
        for scope, path in (("docs", "docs/extra.md"), ("reduced", "eng/report/page.py")):
            with self.subTest(scope=scope):
                # Arrange
                repo = Repository({**POLICY, "reduced": ["eng/report/*.py"]})
                self.addCleanup(repo.close)
                self.api = Qualifications()
                repo.write("src/Core/Code.cs", "class Changed {}")
                original = repo.commit()
                full = self.attest(repo.root, repo.base, original, 30)
                repo.write(path, "changed")
                merged = repo.commit()
                change = self.attest(repo.root, original, merged, 20)

                # WHY: The revert qualifies the original tree again even before the branch moves.
                # A closed PR leaves the same signed evidence. docs/predicates/pr-qualification-v1.md
                (repo.root / path).unlink()
                reverted = repo.commit()
                revert = self.attest(repo.root, merged, reverted, 10)

                # Act
                before = self.gates(merged, repo.root)[0]
                after = self.gates(reverted, repo.root)[0]

                # Assert
                self.assertEqual(full["tree"], revert["tree"])
                self.assertEqual((scope, scope), (change["scope"], revert["scope"]))
                for gate, steps in ((before, [change]), (after, [revert, change])):
                    self.assertEqual(30, gate["runId"])
                    if scope == "docs":
                        self.assertEqual([step["tree"] for step in steps], gate["documentationTrees"])
                    else:
                        self.assertEqual([{"tree": step["tree"], "scope": scope} for step in steps],
                                         gate["qualificationSteps"])

    def test_merge_squash_and_rebase_bind_the_tested_tree_to_the_release_line(self):
        for method in ("merge", "squash", "rebase"):
            with self.subTest(method=method):
                # Arrange
                repo = Repository()
                self.addCleanup(repo.close)
                self.api = Qualifications()
                git(repo.root, "checkout", "-b", "topic")
                repo.write("src/Core/Code.cs", "class Changed {}")
                repo.commit()
                repo.write("README.md", "updated")
                topic = repo.commit()
                git(repo.root, "checkout", "-b", "line", repo.base)
                repo.write("docs/other.md", "unrelated")
                base = repo.commit()

                # WHY: GitHub tests the temporary merge. Rebase rewrites both topic commits,
                # so the first parent of the final commit need not be the signed base.
                # https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request
                git(repo.root, "checkout", "-b", "probe")
                git(repo.root, "merge", "--no-ff", "-m", "temporary", "topic")
                tested = git(repo.root, "rev-parse", "HEAD")
                predicate = self.attest(repo.root, base, tested, 42)
                git(repo.root, "checkout", "line")

                if method == "merge":
                    git(repo.root, "merge", "--no-ff", "-m", "integrate", "topic")
                elif method == "squash":
                    git(repo.root, "merge", "--squash", "topic")
                    repo.commit()
                else:
                    git(repo.root, "rebase", "line", "topic")

                commit = git(repo.root, "rev-parse", "HEAD")

                # Act
                gate = self.gates(commit, repo.root)[0]
                predicate["baseSha"] = topic
                predicate["baseTree"] = qualification.git_tree(repo.root, topic)
                with self.assertRaises(qualification.QualificationError) as raised:
                    self.gates(commit, repo.root)

                # Assert
                self.assertNotEqual(tested, commit)
                self.assertEqual(42, gate["runId"])
                self.assertEqual(qualification.git_tree(repo.root, commit), gate["tree"])
                self.assertIn("first-parent", str(raised.exception))

    def test_shallow_history_needs_the_base_even_for_a_full_run(self):
        # Arrange
        repo = Repository()
        self.addCleanup(repo.close)
        base = repo.commit()
        repo.write("src/Core/Code.cs", "class Changed {}")
        commit = repo.commit()
        self.attest(repo.root, base, commit, 42)
        target = self.output / "shallow"
        git(repo.root, "clone", "--depth=1", repo.root.as_uri(), str(target))

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            self.gates(commit, target)

        git(target, "fetch", "--deepen=1")
        gate = self.gates(commit, target)[0]

        # Assert
        self.assertIn("shallow", str(raised.exception))
        self.assertEqual("true", git(target, "rev-parse", "--is-shallow-repository"))
        self.assertEqual(42, gate["runId"])

    def test_replacement_commit_cannot_substitute_another_tree(self):
        # Arrange
        repo = Repository()
        self.addCleanup(repo.close)
        repo.write("src/Core/Code.cs", "class Changed {}")
        commit = repo.commit()
        self.attest(repo.root, repo.base, commit, 42)
        git(repo.root, "replace", commit, repo.base)

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            self.gates(commit, repo.root)

        # Assert
        self.assertIn("original commit", str(raised.exception))


class SignedBaseTests(unittest.TestCase):
    HEAD, BASE, ROOT = "1" * 40, "2" * 40, "3" * 40
    TREE, PREVIOUS, INITIAL = "a" * 40, "b" * 40, "c" * 40

    def setUp(self):
        self.api = Qualifications()
        self.history = {self.HEAD: (0, self.TREE), self.BASE: (1, self.PREVIOUS), self.ROOT: (2, self.INITIAL)}

    def gates(self, commit=None):
        with patch.object(qualification, "first_parent_history", return_value=self.history):
            return qualification.protected_gates(Path("."), REPOSITORY, commit or self.HEAD, LINE, RELEASE,
                                                 api=self.api, verify=self.api.verify)

    def test_nearest_base_wins_across_versions(self):
        # Arrange
        self.api.add(self.PREVIOUS, "full", 7, self.INITIAL, self.ROOT)
        self.api.add(self.TREE, "full", 99, self.INITIAL, self.ROOT)
        self.api.add(self.TREE, "reduced", 1, self.PREVIOUS, self.BASE)
        self.api.add(self.TREE, "full", 4, self.PREVIOUS, self.BASE)["baseRef"] = "refs/heads/another"

        # Act
        with patch.object(qualification.change_scope, "classify", return_value={"scope": "reduced"}):
            result = self.gates()

        # Assert
        self.assertEqual(7, result[0]["runId"])
        self.assertEqual([], result[0]["documentationTrees"])
        self.assertEqual([{"tree": self.TREE, "scope": "reduced"}], result[0]["qualificationSteps"])

    def test_invalid_nearest_step_never_falls_back_to_a_distant_full_run(self):
        for scope in ("full", "docs", "reduced"):
            for field, value in (("gates", []), ("baseTree", self.INITIAL), ("baseSha", None)):
                with self.subTest(scope=scope, field=field):
                    # Arrange
                    self.api = Qualifications()
                    self.api.add(self.TREE, "full", 1, self.INITIAL, self.ROOT)
                    proof = self.api.add(self.TREE, scope, 2, self.PREVIOUS, self.BASE)
                    proof[field] = value

                    # Act
                    with self.assertRaises(qualification.QualificationError) as raised:
                        self.gates()

                    # Assert
                    self.assertIn(field, str(raised.exception))

    def test_equivalent_proofs_are_stable_across_listing_order(self):
        # Arrange
        self.api.add(self.TREE, "full", 90, self.PREVIOUS, self.BASE)
        self.api.add(self.TREE, "full", 10, self.PREVIOUS, self.BASE)
        entries = next(iter(self.api.items.values()))

        # Act
        first = self.gates()
        entries.reverse()
        second = self.gates()

        # Assert
        self.assertEqual(first, second)
        self.assertEqual(self.TREE, first[0]["tree"])

    def test_conflicting_scopes_on_the_same_base_fail(self):
        # Arrange
        self.api.add(self.TREE, "full", 90, self.PREVIOUS, self.BASE)
        self.api.add(self.TREE, "reduced", 10, self.PREVIOUS, self.BASE)

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            self.gates()

        # Assert
        self.assertIn("Conflicting scopes", str(raised.exception))

    def test_independent_run_cannot_hide_a_missing_gate_on_the_same_base(self):
        # Arrange
        self.api.add(self.TREE, "full", 1, self.PREVIOUS, self.BASE)
        self.api.add(self.TREE, "full", 2, self.PREVIOUS, self.BASE)["gates"] = []

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            self.gates()

        # Assert
        self.assertIn("lacks gates", str(raised.exception))

    def test_only_the_highest_signed_attempt_of_one_run_supplies_its_gates(self):
        # Arrange
        earlier = self.api.add(self.TREE, "full", 7, self.PREVIOUS, self.BASE)
        later = self.api.add(self.TREE, "full", 7, self.PREVIOUS, self.BASE, attempt=2)
        earlier["gates"] = []

        # Act
        selected = self.gates()[0]
        earlier["gates"], later["gates"] = later["gates"], earlier["gates"]
        with self.assertRaises(qualification.QualificationError) as raised:
            self.gates()

        # Assert
        self.assertEqual(2, selected["attempt"])
        self.assertIn("lacks gates", str(raised.exception))

    def test_v1_cannot_certify_reduced(self):
        # Arrange
        self.api.add(self.TREE, "docs", 1, self.PREVIOUS, self.BASE)["scope"] = "reduced"

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            self.gates()

        # Assert
        self.assertIn("pr-qualification-v1.md", str(raised.exception))

    def test_v2_cannot_claim_a_full_product_run(self):
        # Arrange
        self.api.add(self.TREE, "reduced", 1, self.PREVIOUS, self.BASE)["scope"] = "full"

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            self.gates()

        # Assert
        self.assertIn("pr-qualification-v2.md", str(raised.exception))

    def test_verification_error_is_not_an_absent_version(self):
        # Arrange
        self.api.add(self.TREE, "full", 1, self.PREVIOUS, self.BASE)
        self.api.add(self.TREE, "reduced", 2, self.PREVIOUS, self.BASE)
        verified = self.api.verify

        def verify(subject, repository, kind):
            if kind == attestation.PR_REDUCED:
                raise GitHubError("verification failed", code="failed")

            return verified(subject, repository, kind)

        # Act
        with patch.object(self.api, "verify", verify), self.assertRaises(GitHubError) as raised:
            self.gates()

        # Assert
        self.assertIn("verification failed", str(raised.exception))

    def test_missing_base_qualification_fails(self):
        # Arrange
        self.api.add(self.TREE, "reduced", 2, self.PREVIOUS, self.BASE)

        # Act
        with patch.object(qualification.change_scope, "classify", return_value={"scope": "reduced"}), \
                self.assertRaises(qualification.QualificationError) as raised:
            self.gates()

        # Assert
        self.assertIn("b" * 40, str(raised.exception))

    def test_docs_cannot_stand_in_for_reduced(self):
        # Arrange
        self.api.add(self.TREE, "reduced", 2, self.PREVIOUS, self.BASE)
        docs = {"scope": "docs", "nonDocumentation": []}

        # Act
        with patch.object(qualification.change_scope, "classify", return_value=docs), \
                self.assertRaises(qualification.QualificationError) as raised:
            self.gates()

        # Assert
        self.assertIn("attested as reduced but classified as docs", str(raised.exception))

    def test_limit_includes_the_full_tree_and_preserves_legacy_evidence(self):
        # Arrange
        trees = [f"{i:040x}" for i in range(51)]
        commits = [f"{i + 100:040x}" for i in range(51)]
        self.history = {sha: (50 - i, trees[i]) for i, sha in enumerate(commits)}
        self.history[self.ROOT] = (51, self.INITIAL)
        self.api.add(trees[0], "full", 1, self.INITIAL, self.ROOT)
        for run in range(1, len(trees)):
            self.api.add(trees[run], "docs", run + 1, trees[run - 1], commits[run - 1])

        # Act
        with patch.object(qualification.change_scope, "classify", return_value={"scope": "docs"}):
            result = self.gates(commits[49])
            with self.assertRaises(qualification.QualificationError) as raised:
                self.gates(commits[50])

        # Assert
        self.assertEqual(trees[49:0:-1], result[0]["documentationTrees"])
        self.assertNotIn("qualificationSteps", result[0])
        self.assertIn("50 trees", str(raised.exception))
