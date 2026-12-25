import contextlib
import copy
import hashlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools.coverage import coverage, evidence
from tools.coverage.tests.test_coverage import NOW, FakeApi, policy, report

ENVIRONMENT = {"GITHUB_REPOSITORY": "doka-labs/Example", "GITHUB_REPOSITORY_ID": "123456",
               "GITHUB_RUN_ID": "100001", "GITHUB_RUN_ATTEMPT": "2",
               "EVIDENCE_WORKFLOW_REPOSITORY": "doka-labs/workflows", "EVIDENCE_WORKFLOW_SHA": "3" * 40}


def git(root, *arguments):
    return subprocess.run(["git", "-C", str(root), *arguments], capture_output=True, text=True, check=True).stdout


class EvidenceTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name, "repository").resolve()
        self.reports = Path(directory.name, "reports")
        (self.root / "src" / "Core").mkdir(parents=True)
        self.reports.mkdir()
        (self.root / "src" / "Core" / "Thing.cs").write_text("class Thing { }\n", encoding="utf-8")
        git(self.root, "init", "--quiet")
        git(self.root, "add", ".")
        git(self.root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
            "commit", "--quiet", "-m", "Add the source")

    def document(self, lines=((1, 1, 1, 2), (2, 0, 0, 0)), value=None, source=None, context="branch", version=None,
                 environment=None):
        text = report(list(lines), source=source or f"{self.root.as_posix()}/src/Core/Thing.cs")
        (self.reports / "unit.cobertura.xml").write_text(text, encoding="utf-8")
        value = value or policy(line=50, branch=50)
        inventory = []
        merged = coverage.read_reports(self.reports, value, NOW, checkout_roots=(self.root.as_posix(),),
                                       inventory=inventory)
        result = coverage.evaluate(merged, value, ["Doka.Core"])
        return evidence.build(merged, value, ["Doka.Core"], result, inventory, root=self.root, context=context,
                              release_version=version, measured_at=NOW, policy_bytes=b"{}",
                              environment=ENVIRONMENT if environment is None else environment)


class BuildTests(EvidenceTestCase):
    def test_identity_names_the_checked_out_commit_and_the_run(self):
        # Arrange
        commit, tree = git(self.root, "rev-parse", "HEAD").strip(), git(self.root, "rev-parse", "HEAD^{tree}").strip()

        # Act
        identity = self.document()["identity"]

        # Assert
        self.assertEqual({"repository": "doka-labs/Example", "repositoryId": "123456", "commit": commit,
                          "tree": tree, "workflowRepository": "doka-labs/workflows", "workflowCommit": "3" * 40,
                          "runId": "100001", "runAttempt": 2, "context": "branch", "releaseVersion": None,
                          "measuredAt": "2027-01-15T08:00:00Z"}, identity)

    def test_source_of_the_commit_is_resolved_to_its_blob(self):
        # Arrange
        blob = git(self.root, "rev-parse", "HEAD:src/Core/Thing.cs").strip()

        # Act
        sources = self.document()["sources"]

        # Assert
        self.assertEqual([{"id": "s1", "status": "resolved", "path": "src/Core/Thing.cs", "blob": blob}], sources)

    def test_source_outside_the_commit_keeps_its_lines_without_its_path(self):
        # Arrange
        source = "/home/runner/generated/Thing.g.cs"

        # Act
        document = self.document(source=source)

        # Assert
        self.assertEqual(([{"id": "s1", "status": "unresolved", "path": None, "blob": None}], 2),
                         (document["sources"], len(document["assemblies"][0]["classes"][0]["files"][0]["lines"])))

    def test_lines_and_finding_carry_the_measured_counters(self):
        # Arrange
        expected = [{"number": 1, "covered": True, "coveredBranches": 1, "totalBranches": 2},
                    {"number": 2, "covered": False, "coveredBranches": 0, "totalBranches": 0}]

        # Act
        document = self.document()

        # Assert
        finding = document["evaluation"]["findings"][0]
        self.assertEqual((expected, {"covered": 1, "total": 2}, {"covered": 1, "total": 2}, "passed"),
                         (document["assemblies"][0]["classes"][0]["files"][0]["lines"], finding["lines"],
                          finding["branches"], document["evaluation"]["status"]))

    def test_failed_gate_gives_failed_evidence_with_its_problem(self):
        # Arrange
        value = policy(line=90, branch=50)

        # Act
        evaluation = self.document(value=value)["evaluation"]

        # Assert
        self.assertEqual(("failed", ["Doka.Core line coverage 50.00% is below 90.00%."]),
                         (evaluation["status"], evaluation["findings"][0]["problems"]))

    def test_report_is_named_with_its_digest(self):
        # Arrange
        document = self.document()

        # Act
        reports = document["measurement"]["reports"]

        # Assert
        digest = hashlib.sha256((self.reports / "unit.cobertura.xml").read_bytes()).hexdigest()
        self.assertEqual([{"file": "unit.cobertura.xml", "sha256": digest}], reports)

    def test_release_candidate_measurement_names_its_version(self):
        # Arrange
        version = "1.4.0-rc.1"

        # Act
        identity = self.document(context="release-candidate", version=version)["identity"]

        # Assert
        self.assertEqual(("release-candidate", "1.4.0-rc.1"), (identity["context"], identity["releaseVersion"]))

    def test_version_outside_a_release_candidate_fails(self):
        # Arrange
        version = "1.4.0"

        # Act
        with self.assertRaises(coverage.CoverageError) as raised:
            self.document(context="branch", version=version)

        # Assert
        self.assertIn("A release-candidate measurement names its version", str(raised.exception))

    def test_run_without_a_repository_id_fails(self):
        # Arrange
        environment = {**ENVIRONMENT, "GITHUB_REPOSITORY_ID": ""}

        # Act
        with self.assertRaises(coverage.CoverageError) as raised:
            self.document(environment=environment)

        # Assert
        self.assertIn("identity.repositoryId must be a positive decimal number", str(raised.exception))


class ParseTests(EvidenceTestCase):
    def failure(self, document):
        with self.assertRaises(coverage.CoverageError) as raised:
            evidence.parse(evidence.serialize(document))

        return str(raised.exception)

    def test_written_evidence_is_read_back_unchanged(self):
        # Arrange
        document = self.document()
        path = self.reports / "coverage-evidence.json"

        # Act
        digest = evidence.write(path, document)

        # Assert
        self.assertEqual((document, hashlib.sha256(path.read_bytes()).hexdigest()),
                         (evidence.parse(path.read_bytes()), digest))

    def test_equal_documents_give_equal_bytes(self):
        # Arrange
        first, second = self.document(), self.document()

        # Act
        data = evidence.serialize(first), evidence.serialize(second)

        # Assert
        self.assertEqual(data[0], data[1])

    def test_evidence_in_another_spacing_fails(self):
        # Arrange
        data = json.dumps(self.document(), indent=2, sort_keys=True).encode("ascii")

        # Act
        with self.assertRaises(coverage.CoverageError) as raised:
            evidence.parse(data)

        # Assert
        self.assertIn("not in its canonical form", str(raised.exception))

    def test_finding_with_other_counters_than_the_lines_fails(self):
        # Arrange
        document = self.document()
        document["evaluation"]["findings"][0]["lines"] = {"covered": 2, "total": 2}

        # Act
        message = self.failure(document)

        # Assert
        self.assertIn("The finding of Doka.Core differs from the measured lines.", message)

    def test_schema_version_must_be_integer_one(self):
        for version in (True, 1.0, "1", None, 2):
            with self.subTest(version=version):
                # Arrange
                document = {**self.document(), "schemaVersion": version}

                # Act
                message = self.failure(document)

                # Assert
                self.assertIn("is not doka.coverage-evidence with schemaVersion 1", message)

    def test_passing_finding_below_assembly_floor_fails(self):
        for field in ("minimumLinePercent", "minimumBranchPercent"):
            with self.subTest(field=field):
                # Arrange
                document = self.document(context="release-candidate", version="1.0.0")
                document["policy"]["snapshot"]["assemblies"][0][field] = 90
                document["evaluation"]["findings"][0][field] = 90

                # Act
                message = self.failure(document)

                # Assert
                self.assertIn("The status of Doka.Core differs from the gate", message)

    def test_passing_assembly_does_not_excuse_a_missed_critical_class_floor(self):
        # Arrange
        value = policy(line=50, branch=None, critical=[("Doka.Core.Thing", 90)])
        document = self.document(lines=((1, 1, 0, 0), (2, 0, 0, 0)), value=value)
        document["evaluation"]["findings"][1].update(status="passed", problems=[])
        document["evaluation"]["status"] = "passed"

        # Act
        message = self.failure(document)

        # Assert
        self.assertIn("The status of Doka.Core.Thing differs from the gate", message)

    def generated(self):
        """Return evidence whose critical class has one covered line of its own and one missed async line."""
        own = report([(1, 1, 0, 0)], source=f"{self.root.as_posix()}/src/Core/Thing.cs")
        (self.reports / "own.cobertura.xml").write_text(own, encoding="utf-8")
        compiled = report([(2, 0, 0, 0)], source=f"{self.root.as_posix()}/src/Core/Thing.cs",
                          class_name="Doka.Core.Thing/&lt;RunAsync&gt;d__2")
        (self.reports / "async.cobertura.xml").write_text(compiled, encoding="utf-8")
        return self.document(lines=((1, 1, 0, 0),),
                             value=policy(line=50, branch=None, critical=[("Doka.Core.Thing", 50)]))

    def test_evidence_names_the_critical_class_rule_and_counts_generated_classes(self):
        # Arrange
        document = self.generated()

        # Act
        parsed = evidence.parse(evidence.serialize(document))

        # Assert
        self.assertEqual(("with-generated-classes-v1", {"covered": 1, "total": 2}),
                         (parsed["measurement"]["criticalClasses"], parsed["evaluation"]["findings"][1]["lines"]))

    def test_evidence_without_the_rule_is_replayed_with_the_own_lines_of_a_critical_class(self):
        # Arrange
        document = self.generated()
        del document["measurement"]["criticalClasses"]
        document["evaluation"]["findings"][1]["lines"] = {"covered": 1, "total": 1}

        # Act
        parsed = evidence.parse(evidence.serialize(document))

        # Assert
        self.assertEqual({"covered": 1, "total": 1}, parsed["evaluation"]["findings"][1]["lines"])

    def test_evidence_counted_by_the_other_rule_fails(self):
        # Arrange
        document = self.generated()
        del document["measurement"]["criticalClasses"]

        # Act
        message = self.failure(document)

        # Assert
        self.assertIn("The finding of Doka.Core.Thing differs from the measured lines.", message)

    def test_evidence_with_an_unknown_critical_class_rule_fails(self):
        for rule in (None, "with-generated-classes-v2"):
            with self.subTest(rule=rule):
                # Arrange
                document = self.generated()
                document["measurement"]["criticalClasses"] = rule

                # Act
                message = self.failure(document)

                # Assert
                self.assertIn("unknown aggregation, scope or critical class rule", message)

    def test_exact_floors_pass_for_an_earlier_release_attempt(self):
        # Arrange
        value = policy(line=50, branch=None, critical=[("Doka.Core.Thing", 50)])
        document = self.document(lines=((1, 1, 0, 0), (2, 0, 0, 0)), value=value,
                                 context="release-candidate", version="1.0.0",
                                 environment={**ENVIRONMENT, "GITHUB_RUN_ATTEMPT": "1"})
        data = evidence.serialize(document)

        # Act
        parsed = evidence.parse(data)

        # Assert
        self.assertEqual(1, parsed["identity"]["runAttempt"])
        self.assertEqual(["passed", "passed"], [item["status"] for item in parsed["evaluation"]["findings"]])

    def test_passed_status_beside_a_failed_finding_fails(self):
        # Arrange
        document = self.document(value=policy(line=90, branch=50))
        document["evaluation"]["status"] = "passed"

        # Act
        message = self.failure(document)

        # Assert
        self.assertIn("evaluation.status differs from its findings.", message)

    def test_failed_finding_keeps_the_producers_original_wording(self):
        # Arrange
        document = self.document(value=policy(line=90, branch=50))
        document["evaluation"]["findings"][0]["problems"] = ["Doka.Core missed the line floor."]
        data = evidence.serialize(document)

        # Act
        parsed = evidence.parse(data)

        # Assert
        self.assertEqual(document, parsed)

    def test_malformed_shipped_assembly_fails_before_gate_replay(self):
        # Arrange
        document = self.document()
        document["policy"]["shippedAssemblies"] = [{}]

        # Act
        message = self.failure(document)

        # Assert
        self.assertIn("policy is invalid", message)

    def test_finding_with_another_floor_than_the_policy_fails(self):
        # Arrange
        document = self.document()
        document["evaluation"]["findings"][0]["minimumLinePercent"] = 1

        # Act
        message = self.failure(document)

        # Assert
        self.assertIn("The finding of Doka.Core does not belong to its policy entry.", message)

    def test_source_path_that_leaves_the_checkout_fails(self):
        # Arrange
        document = self.document()
        document["sources"][0]["path"] = "../secret.cs"

        # Act
        message = self.failure(document)

        # Assert
        self.assertIn("Source s1 does not name a file of the commit.", message)

    def test_unknown_field_fails(self):
        # Arrange
        document = self.document()
        document["extra"] = True

        # Act
        message = self.failure(document)

        # Assert
        self.assertIn("is not doka.coverage-evidence with schemaVersion 1", message)

    def test_line_repeated_in_a_file_fails(self):
        # Arrange
        document = self.document()
        lines = document["assemblies"][0]["classes"][0]["files"][0]["lines"]
        lines.append(copy.deepcopy(lines[0]))

        # Act
        message = self.failure(document)

        # Assert
        self.assertIn("A line of Doka.Core.Thing is invalid or repeated.", message)

    def test_assembly_outside_the_policy_fails(self):
        # Arrange
        document = self.document()
        document["assemblies"].append({"name": "Doka.Other", "classes": []})

        # Act
        message = self.failure(document)

        # Assert
        self.assertIn("assemblies must be exactly the policy's assemblies.", message)


class CommandLineTests(EvidenceTestCase):
    def run_gate(self, value, *extra):
        (self.reports / "unit.cobertura.xml").write_text(
            report([(1, 1, 1, 2), (2, 0, 0, 0)], source=f"{self.root.as_posix()}/src/Core/Thing.cs",
                   timestamp=0), encoding="utf-8")
        path = self.root / "coverage-policy.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        output = self.reports / "out" / "coverage-evidence.json"
        with mock.patch.dict(os.environ, ENVIRONMENT), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()) as errors:
            code = coverage.main(["--reports", str(self.reports), "--policy", str(path), "--checkout-root",
                                  self.root.as_posix(), "--repository-root", str(self.root), "--evidence-out",
                                  str(output), *extra])

        return code, output, errors.getvalue()

    def test_pr_evidence_replays_the_effective_floors_and_identifies_the_proposed_policy(self):
        # Arrange
        base = policy(line=60, branch=40)
        api = FakeApi(json.dumps(base).encode("utf-8"))
        arguments = ("--context", "pull-request", "--base-repository", "doka-labs/Example",
                     "--base-ref", "refs/heads/main")

        for proposed in (None, 30, 70):
            with self.subTest(branch=proposed):
                value = policy(line=40, branch=proposed)
                expected = policy(line=60, branch=40 if proposed == 30 else proposed)
                digest = hashlib.sha256(json.dumps(value).encode("utf-8")).hexdigest()

                # Act
                with mock.patch("tools.release_lines.github.GitHub", return_value=api):
                    code, output, errors = self.run_gate(value, *arguments)

                document = evidence.parse(output.read_bytes())

                # Assert
                self.assertEqual(1, code, errors)
                self.assertEqual("failed", document["evaluation"]["status"])
                self.assertEqual(expected, document["policy"]["snapshot"])
                self.assertEqual(digest, document["policy"]["sha256"])

    def test_passing_gate_writes_passed_evidence(self):
        # Arrange
        value = policy(line=50, branch=50)

        # Act
        code, output, _ = self.run_gate(value)

        # Assert
        self.assertEqual((0, "passed"), (code, evidence.parse(output.read_bytes())["evaluation"]["status"]))

    def test_failing_gate_fails_and_still_writes_failed_evidence(self):
        # Arrange
        value = policy(line=90, branch=50)

        # Act
        code, output, errors = self.run_gate(value)

        # Assert
        self.assertEqual((1, "failed", "::error::Doka.Core line coverage 50.00% is below 90.00%.\n"),
                         (code, evidence.parse(output.read_bytes())["evaluation"]["status"], errors))

    def test_evidence_names_the_digest_of_the_policy_file(self):
        # Arrange
        value = policy(line=50, branch=50)

        # Act
        _, output, _ = self.run_gate(value)

        # Assert
        digest = hashlib.sha256((self.root / "coverage-policy.json").read_bytes()).hexdigest()
        self.assertEqual(digest, evidence.parse(output.read_bytes())["policy"]["sha256"])

    def test_invalid_report_writes_no_evidence(self):
        # Arrange
        value = policy(line=50, branch=50, max_age=60)

        # Act
        code, output, errors = self.run_gate(value)

        # Assert
        self.assertEqual((1, False, "::error::unit.cobertura.xml has no valid timestamp.\n"),
                         (code, output.exists(), errors))


if __name__ == "__main__":
    unittest.main()
