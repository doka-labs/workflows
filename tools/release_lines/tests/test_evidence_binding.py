import hashlib
import json
from pathlib import Path

from tools.coverage import coverage, evidence
from tools.coverage.tests.test_coverage import NOW, policy
from tools.coverage.tests.test_evidence import ENVIRONMENT, EvidenceTestCase, git
from tools.quality_dashboard import quality
from tools.release_lines import qualification

VERSION = "1.4.0-rc.1"
GATES = [{"name": "required / Required", "kind": "protected-check", "workflow": ".github/workflows/ci.yml",
          "runId": 7, "attempt": 1, "pullRequest": 3, "tree": "c" * 40, "documentationTrees": []},
         {"name": "coverage / Gate", "kind": "candidate-produced", "jobs": ["coverage / Gate"],
          "conclusion": "success", "runId": 100001, "attempt": 2}]
TESTS = [{"assembly": "Doka.Core.Tests", "project": "tests/Doka.Core.Tests/Doka.Core.Tests.csproj", "passed": 9,
          "skipped": 1, "trx": [{"file": "unit.trx", "sha256": "d" * 64}]}]
SNAPSHOT = {"sourceRef": "refs/heads/main", "qualificationOnly": False}
REGRESSION = {"baseline": None, "status": "unavailable", "lines": None, "branches": None, "assemblies": [],
              "problems": [], "reason": "No earlier release of the line has coverage evidence."}


class BindingTestCase(EvidenceTestCase):
    def setUp(self):
        super().setUp()
        self.policy = policy(line=50, branch=50)
        (self.root / ".github").mkdir()
        (self.root / coverage.POLICY_PATH).write_text(json.dumps(self.policy), encoding="utf-8")
        self.environment = {**ENVIRONMENT, "GITHUB_SHA": git(self.root, "rev-parse", "HEAD").strip()}
        self.tree = git(self.root, "rev-parse", "HEAD^{tree}").strip()

    def evidence_file(self, value=None, context="release-candidate", version=VERSION, environment=None,
                      policy_bytes=None):
        document = self.document(value=value or self.policy, context=context, version=version,
                                 environment=environment or self.environment)
        if policy_bytes is None:
            policy_bytes = (self.root / coverage.POLICY_PATH).read_bytes()

        document["policy"]["sha256"] = hashlib.sha256(policy_bytes).hexdigest()
        path = self.reports / "coverage-evidence.json"
        evidence.write(path, document)
        return path

    def read(self, path, environment=None, version=VERSION, packages=("Doka.Core",)):
        return qualification.read_coverage_evidence(path, environment or self.environment, self.root,
                                                    tree=self.tree, version=version, packages=list(packages))

    def failure(self, path, **options):
        with self.assertRaises(qualification.QualificationError) as raised:
            self.read(path, **options)

        return str(raised.exception)


class ReadCoverageEvidenceTests(BindingTestCase):
    def test_evidence_of_this_candidate_and_run_is_accepted_with_its_digest(self):
        # Arrange
        path = self.evidence_file()

        # Act
        document, digest = self.read(path)

        # Assert
        self.assertEqual((hashlib.sha256(path.read_bytes()).hexdigest(), "passed"),
                         (digest, document["evaluation"]["status"]))

    def test_historical_rule_is_rejected_for_this_candidate_even_without_critical_classes(self):
        # Arrange
        path = self.evidence_file()
        document = evidence.parse(path.read_bytes())
        del document["measurement"]["criticalClasses"]
        evidence.write(path, document)

        # Act
        message = self.failure(path)

        # Assert
        self.assertIn("measurement.criticalClasses", message)

    def test_evidence_of_another_run_fails(self):
        # Arrange
        path = self.evidence_file()

        # Act
        message = self.failure(path, environment={**self.environment, "GITHUB_RUN_ID": "100002"})

        # Assert
        self.assertEqual("The coverage evidence belongs to another candidate or run: runId.", message)

    def test_evidence_of_another_commit_fails(self):
        # Arrange
        path = self.evidence_file()

        # Act
        message = self.failure(path, environment={**self.environment, "GITHUB_SHA": "b" * 40})

        # Assert
        self.assertEqual("The coverage evidence belongs to another candidate or run: commit.", message)

    def test_evidence_of_another_repository_fails(self):
        # Arrange
        path = self.evidence_file()

        # Act
        message = self.failure(path, environment={**self.environment, "GITHUB_REPOSITORY": "doka-labs/Other",
                                                  "GITHUB_REPOSITORY_ID": "7"})

        # Assert
        self.assertEqual("The coverage evidence belongs to another candidate or run: repository, repositoryId.",
                         message)

    def test_evidence_of_another_version_fails(self):
        # Arrange
        path = self.evidence_file()

        # Act
        message = self.failure(path, version="1.4.0")

        # Assert
        self.assertEqual("The coverage evidence belongs to another candidate or run: releaseVersion.", message)

    def test_evidence_of_a_pull_request_fails(self):
        # Arrange
        path = self.evidence_file(context="pull-request", version=None)

        # Act
        message = self.failure(path)

        # Assert
        self.assertEqual("The coverage evidence belongs to another candidate or run: context, releaseVersion.",
                         message)

    def test_evidence_measured_by_another_tool_commit_fails(self):
        # Arrange
        path = self.evidence_file()

        # Act
        message = self.failure(path, environment={**self.environment, "EVIDENCE_WORKFLOW_SHA": "4" * 40})

        # Assert
        self.assertEqual("The coverage evidence belongs to another candidate or run: workflowCommit.", message)

    def test_evidence_of_a_later_attempt_fails(self):
        # Arrange
        path = self.evidence_file()

        # Act
        message = self.failure(path, environment={**self.environment, "GITHUB_RUN_ATTEMPT": "1"})

        # Assert
        self.assertEqual("The coverage evidence comes from a later attempt than this qualification.", message)

    def test_evidence_of_an_earlier_attempt_is_accepted(self):
        # Arrange
        path = self.evidence_file()

        # Act
        document, _ = self.read(path, environment={**self.environment, "GITHUB_RUN_ATTEMPT": "3"})

        # Assert
        self.assertEqual(2, document["identity"]["runAttempt"])

    def test_evidence_of_a_failed_gate_fails(self):
        # Arrange
        self.policy = policy(line=90, branch=50)
        (self.root / coverage.POLICY_PATH).write_text(json.dumps(self.policy), encoding="utf-8")
        path = self.evidence_file()

        # Act
        message = self.failure(path)

        # Assert
        self.assertEqual("The coverage evidence reports a failed coverage gate.", message)

    def test_evidence_measured_against_lower_floors_than_the_candidates_policy_fails(self):
        # Arrange
        path = self.evidence_file(value=policy(line=10, branch=10))

        # Act
        message = self.failure(path)

        # Assert
        self.assertEqual("The coverage evidence was measured against another policy than the candidate's.", message)

    def test_evidence_with_another_policy_digest_fails(self):
        # Arrange
        path = self.evidence_file(policy_bytes=b"{}")

        # Act
        message = self.failure(path)

        # Assert
        self.assertEqual("The coverage evidence was measured against another policy than the candidate's.", message)

    def test_evidence_for_other_shipped_assemblies_fails(self):
        # Arrange
        path = self.evidence_file()

        # Act
        message = self.failure(path, packages=("Doka.Core", "Doka.More"))

        # Assert
        self.assertEqual("The coverage evidence was measured against another policy than the candidate's.", message)

    def test_evidence_changed_after_the_gate_fails(self):
        # Arrange
        path = self.evidence_file()
        path.write_bytes(path.read_bytes().replace(b'"covered":true', b'"covered":false'))

        # Act
        message = self.failure(path)

        # Assert
        self.assertIn("The coverage evidence cannot be used: The finding of Doka.Core differs", message)

    def test_missing_evidence_file_fails(self):
        # Arrange
        path = self.reports / "absent.json"

        # Act
        message = self.failure(path)

        # Assert
        self.assertIn("The coverage evidence cannot be used", message)


class WriteEvidenceTests(BindingTestCase):
    def write(self):
        path = self.evidence_file()
        document, digest = self.read(path)
        output = self.reports / "qualification"
        digests = qualification.write_evidence(output, path, document, digest, self.environment, snapshot=SNAPSHOT,
                                               gates=GATES, tests=TESTS, regression=REGRESSION, now=NOW)
        return path, output / "evidence", digests

    def test_coverage_evidence_is_kept_byte_for_byte(self):
        # Arrange
        path, directory, digests = self.write()

        # Act
        kept = (directory / "coverage-evidence.json").read_bytes()

        # Assert
        self.assertEqual((path.read_bytes(), hashlib.sha256(kept).hexdigest()),
                         (kept, digests["coverage-evidence.json"]))

    def test_quality_evidence_names_the_coverage_evidence_and_the_results(self):
        # Arrange
        _, directory, digests = self.write()

        # Act
        report = quality.parse((directory / "quality-evidence.json").read_bytes())

        # Assert
        self.assertEqual(
            ({"asset": "coverage-evidence.json", "sha256": digests["coverage-evidence.json"], "status": "passed"},
             [{"assembly": "Doka.Core.Tests", "project": "tests/Doka.Core.Tests/Doka.Core.Tests.csproj",
               "passed": 9, "skipped": 1, "results": [{"file": "unit.trx", "sha256": "d" * 64}]}],
             [{"name": "required / Required", "kind": "protected-check"},
              {"name": "coverage / Gate", "kind": "candidate-produced"}]),
            (report["coverage"], report["tests"], report["gates"]))

    def test_quality_evidence_names_the_line_and_the_attempt_of_the_qualification(self):
        # Arrange
        _, directory, _ = self.write()

        # Act
        identity = quality.parse((directory / "quality-evidence.json").read_bytes())["identity"]

        # Assert
        self.assertEqual(("refs/heads/main", False, 2, VERSION, "2027-01-15T08:00:00Z"),
                         (identity["releaseLine"], identity["qualificationOnly"], identity["runAttempt"],
                          identity["releaseVersion"], identity["qualifiedAt"]))

    def test_digest_of_the_quality_evidence_is_the_digest_of_its_file(self):
        # Arrange
        _, directory, digests = self.write()

        # Act
        digest = hashlib.sha256((directory / "quality-evidence.json").read_bytes()).hexdigest()

        # Assert
        self.assertEqual(digests["quality-evidence.json"], digest)


class CoverageInputTests(BindingTestCase):
    def settings(self, enabled):
        (self.root / ".github" / "quality-dashboard.json").write_text(json.dumps(
            {"schemaVersion": 1, "enabled": enabled, "includePrereleases": False, "publishSourceText": False}),
            encoding="utf-8")

    def test_repository_with_a_dashboard_needs_the_coverage_evidence(self):
        # Arrange
        self.settings(True)

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            qualification.require_coverage_input(self.root, None)

        # Assert
        self.assertIn("needs the coverage evidence of this run's coverage gate", str(raised.exception))

    def test_repository_without_dashboard_settings_qualifies_without_evidence(self):
        # Arrange
        root = self.root

        # Act
        result = qualification.require_coverage_input(root, None)

        # Assert
        self.assertIsNone(result)

    def test_repository_with_a_disabled_dashboard_qualifies_without_evidence(self):
        # Arrange
        self.settings(False)

        # Act
        result = qualification.require_coverage_input(self.root, None)

        # Assert
        self.assertIsNone(result)

    def test_invalid_dashboard_settings_fail(self):
        # Arrange
        (self.root / ".github" / "quality-dashboard.json").write_text('{"schemaVersion": 1}', encoding="utf-8")

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            qualification.require_coverage_input(self.root, Path("unused"))

        # Assert
        self.assertIn("quality-dashboard.json must use schemaVersion 1 with exactly", str(raised.exception))
