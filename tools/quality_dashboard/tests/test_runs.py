import copy
import hashlib
import io
import unittest
import zipfile

from tools.coverage import coverage
from tools.quality_dashboard import fixture, quality, runs
from tools.release_lines.github import GitHubError
from tools.release_lines.tests.test_qualification import trx

ASSEMBLY = "Doka.Example.Tests"
REPOSITORY = "doka-labs/Example"


def archive(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as target:
        for name, content in files.items():
            target.writestr(name, content)

    return data.getvalue()


class Artifacts:
    def __init__(self, artifacts):
        self.artifacts = artifacts
        self.requests = []
        self.downloads = []

    def request(self, route, *arguments, **options):
        self.requests.append(route)
        return {"total_count": len(self.artifacts), "artifacts": [
            {"id": index, "name": name, "expired": expired}
            for index, (name, expired, _) in enumerate(self.artifacts)]}

    def download(self, repository, artifact):
        self.downloads.append(artifact["name"])
        content = self.artifacts[artifact["id"]][2]
        if content is None:
            raise GitHubError("Cannot download the artifact.")

        return content


class RecoverTests(unittest.TestCase):
    def setUp(self):
        self.first = trx([(ASSEMBLY, "Passed", None), (ASSEMBLY, "Passed", None)]).encode("utf-8")
        self.second = trx([(ASSEMBLY, "Passed", None), (ASSEMBLY, "NotExecuted", "not on this engine")]).encode("utf-8")
        self.document = copy.deepcopy(fixture.releases()[-1]["evidence"]["quality"])
        self.document["tests"] = [{
            "assembly": ASSEMBLY, "project": f"tests/{ASSEMBLY}/{ASSEMBLY}.csproj", "passed": 3, "skipped": 1,
            "results": [{"file": "integration.trx", "sha256": hashlib.sha256(self.first).hexdigest()},
                        {"file": "integration.trx", "sha256": hashlib.sha256(self.second).hexdigest()}]}]
        quality.check(self.document)

    def recover(self, artifacts):
        self.api = Artifacts(artifacts)
        return runs.recover(self.api, REPOSITORY, self.document, download=self.api.download)

    def test_counts_of_every_run_come_from_the_result_files_of_the_release_run(self):
        # Arrange
        artifacts = [("results-engine-a", False, archive({"integration.trx": self.first})),
                     ("results-engine-b", False, archive({"integration.trx": self.second}))]

        # Act
        document, kept = self.recover(artifacts)

        # Assert
        self.assertEqual((None, [("results-engine-a", 2, 0), ("results-engine-b", 1, 1)]),
                         (kept, [(entry["run"], entry["passed"], entry["skipped"])
                                 for entry in document["tests"][0]["results"]]))

    def test_recovered_document_is_valid_and_the_given_one_is_unchanged(self):
        # Arrange
        given = copy.deepcopy(self.document)
        artifacts = [("results-engine-a", False, archive({"integration.trx": self.first})),
                     ("results-engine-b", False, archive({"integration.trx": self.second}))]

        # Act
        document, _ = self.recover(artifacts)
        quality.check(document)

        # Assert
        self.assertEqual(given, self.document)

    def test_document_with_recorded_runs_is_returned_without_a_request(self):
        # Arrange
        artifacts = [("results-engine-a", False, archive({"integration.trx": self.first})),
                     ("results-engine-b", False, archive({"integration.trx": self.second}))]
        self.document, _ = self.recover(artifacts)

        # Act
        document, kept = self.recover(artifacts)

        # Assert
        self.assertEqual((self.document, None, []), (document, kept, self.api.requests))

    def test_expired_artifact_keeps_the_sum(self):
        # Arrange
        artifacts = [("results-engine-a", False, archive({"integration.trx": self.first})),
                     ("results-engine-b", True, archive({"integration.trx": self.second}))]

        # Act
        document, kept = self.recover(artifacts)

        # Assert
        self.assertEqual((self.document, "a result file of the release run is no longer among its artifacts",
                          ["results-engine-a"]), (document, kept, self.api.downloads))

    def test_file_with_other_bytes_than_the_attested_digest_is_not_counted(self):
        # Arrange
        other = trx([(ASSEMBLY, "Passed", None)] * 9).encode("utf-8")
        artifacts = [("results-engine-a", False, archive({"integration.trx": self.first})),
                     ("results-engine-b", False, archive({"integration.trx": other}))]

        # Act
        document, kept = self.recover(artifacts)

        # Assert
        self.assertEqual((self.document, "a result file of the release run is no longer among its artifacts"),
                         (document, kept))

    def test_failed_download_keeps_the_sum(self):
        # Arrange
        artifacts = [("results-engine-a", False, None)]

        # Act
        document, kept = self.recover(artifacts)

        # Assert
        self.assertEqual((self.document, "Cannot download the artifact."), (document, kept))

    def test_artifact_that_is_no_archive_keeps_the_sum(self):
        # Arrange
        artifacts = [("results-engine-a", False, b"not a zip archive")]

        # Act
        document, kept = self.recover(artifacts)

        # Assert
        self.assertEqual((self.document, "File is not a zip file"), (document, kept))

    def test_failed_download_of_another_artifact_does_not_end_the_search(self):
        # Arrange
        artifacts = [("packages", False, None),
                     ("results-engine-a", False, archive({"integration.trx": self.first})),
                     ("results-engine-b", False, archive({"integration.trx": self.second}))]

        # Act
        document, kept = self.recover(artifacts)

        # Assert
        self.assertEqual((None, ["results-engine-a", "results-engine-b"], ["packages", "results-engine-a",
                                                                         "results-engine-b"]),
                         (kept, [entry["run"] for entry in document["tests"][0]["results"]], self.api.downloads))

    def test_result_file_of_an_earlier_attempt_is_found_beside_a_later_artifact_of_the_same_name(self):
        # Arrange
        later = trx([(ASSEMBLY, "Passed", None)] * 5).encode("utf-8")
        artifacts = [("results-engine-a", False, archive({"integration.trx": later})),
                     ("results-engine-a", False, archive({"integration.trx": self.first})),
                     ("results-engine-b", False, archive({"integration.trx": self.second}))]

        # Act
        document, kept = self.recover(artifacts)

        # Assert
        self.assertEqual((None, [("results-engine-a", 2, 0), ("results-engine-b", 1, 1)]),
                         (kept, [(entry["run"], entry["passed"], entry["skipped"])
                                 for entry in document["tests"][0]["results"]]))

    def test_nothing_is_downloaded_after_every_result_file_is_found(self):
        # Arrange
        artifacts = [("results-engine-a", False, archive({"integration.trx": self.first})),
                     ("results-engine-b", False, archive({"integration.trx": self.second})),
                     ("packages", False, archive({"package.nupkg": b"0"}))]

        # Act
        self.recover(artifacts)

        # Assert
        self.assertEqual(["results-engine-a", "results-engine-b"], self.api.downloads)

    def test_response_without_the_artifact_list_keeps_the_sum(self):
        # Arrange
        self.api = Artifacts([])
        self.api.request = lambda route, *arguments, **options: []

        # Act
        document, kept = runs.recover(self.api, REPOSITORY, self.document, download=self.api.download)

        # Assert
        self.assertEqual((self.document, "Workflow artifacts listing is inconsistent."),
                         (document, kept))


class AttestedRunsTests(unittest.TestCase):
    def setUp(self):
        self.document = copy.deepcopy(fixture.releases()[-1]["evidence"]["quality"])
        self.item = self.document["tests"][0]
        self.item["results"] = [{"file": "unit.trx", "sha256": "1" * 64}, {"file": "unit.trx", "sha256": "2" * 64}]
        self.predicate = {"tests": [{"assembly": self.item["assembly"], "trx": [
            {"file": "unit.trx", "sha256": "1" * 64, "run": "results-a", "passed": self.item["passed"] - 1,
             "skipped": self.item["skipped"]},
            {"file": "unit.trx", "sha256": "2" * 64, "run": "results-b", "passed": 1, "skipped": 0}]}]}

    def test_runs_of_the_attested_qualification_are_taken(self):
        # Arrange
        predicate = self.predicate

        # Act
        document = runs.attested(self.document, predicate)

        # Assert
        self.assertEqual(["results-a", "results-b"], [entry["run"] for entry in document["tests"][0]["results"]])

    def test_qualification_from_before_the_runs_were_recorded_gives_none(self):
        # Arrange
        self.predicate["tests"][0]["trx"] = [{"file": "unit.trx", "sha256": "1" * 64},
                                             {"file": "unit.trx", "sha256": "2" * 64}]

        # Act
        document = runs.attested(self.document, self.predicate)

        # Assert
        self.assertIsNone(document)

    def test_runs_that_do_not_add_up_to_the_evidence_give_none(self):
        # Arrange
        self.predicate["tests"][0]["trx"][1]["passed"] = 5

        # Act
        document = runs.attested(self.document, self.predicate)

        # Assert
        self.assertIsNone(document)

    def test_qualification_that_names_another_result_file_gives_none(self):
        # Arrange
        self.predicate["tests"][0]["trx"][1]["sha256"] = "3" * 64

        # Act
        document = runs.attested(self.document, self.predicate)

        # Assert
        self.assertIsNone(document)


class EvidenceAssetFormatTests(unittest.TestCase):
    def test_asset_names_a_result_file_by_file_and_digest_alone(self):
        # Arrange
        measured = fixture.releases()[-1]["evidence"]["coverage"]
        tests = [{"assembly": "Fixture.Tests", "project": "tests/Fixture.Tests/Fixture.Tests.csproj", "passed": 3,
                  "skipped": 1, "trx": [{"file": "unit.trx", "sha256": "1" * 64, "run": "results-a", "passed": 3,
                                         "skipped": 1}]}]

        # Act
        document = quality.build(measured, "d" * 64, release_line="refs/heads/main", qualification_only=False,
                                 run_attempt=1, tests=tests, gates=[{"name": "g", "kind": "protected-check"}],
                                 qualified_at="2026-12-01T00:10:00Z",
                                 regression=fixture.releases()[-1]["evidence"]["quality"]["regression"])

        # Assert
        self.assertEqual([{"file": "unit.trx", "sha256": "1" * 64}], document["tests"][0]["results"])


class ResultEntryTests(unittest.TestCase):
    def setUp(self):
        self.document = copy.deepcopy(fixture.releases()[-1]["evidence"]["quality"])
        self.item = self.document["tests"][0]
        self.item["results"] = [
            {"file": "unit.trx", "sha256": "1" * 64, "run": "results-a", "passed": self.item["passed"] - 1,
             "skipped": self.item["skipped"]},
            {"file": "unit.trx", "sha256": "2" * 64, "run": "results-b", "passed": 1, "skipped": 0}]

    def failure(self):
        with self.assertRaises(coverage.CoverageError) as raised:
            quality.check(self.document)

        return str(raised.exception)

    def test_runs_that_add_up_to_the_counts_of_the_project_are_valid(self):
        # Arrange
        document = self.document

        # Act
        quality.check(document)

        # Assert
        self.assertEqual(self.item["passed"], sum(entry["passed"] for entry in self.item["results"]))

    def test_quality_schema_version_must_be_the_integer_one(self):
        for version in (True, 1.0, "1", None, 2):
            with self.subTest(version=version):
                # Arrange
                self.document["schemaVersion"] = version

                # Act
                message = self.failure()

                # Assert
                self.assertIn("schemaVersion 1", message)

    def test_runs_that_do_not_add_up_fail(self):
        # Arrange
        self.item["results"][1]["passed"] = 2

        # Act
        message = self.failure()

        # Assert
        self.assertEqual(f"The result files of {self.item['assembly']} do not add up to its counts.", message)

    def test_project_with_and_without_recorded_runs_fails(self):
        # Arrange
        self.item["results"][1] = {"file": "unit.trx", "sha256": "2" * 64}

        # Act
        message = self.failure()

        # Assert
        self.assertEqual(f"The result files of {self.item['assembly']} do not add up to its counts.", message)

    def test_run_name_with_a_path_fails(self):
        # Arrange
        self.item["results"][0]["run"] = "results/a"

        # Act
        message = self.failure()

        # Assert
        self.assertEqual(f"A result file of {self.item['assembly']} has an invalid run or count.", message)

    def test_run_without_results_fails(self):
        # Arrange
        self.item["results"][1].update(passed=0, skipped=0)

        # Act
        message = self.failure()

        # Assert
        self.assertEqual(f"A result file of {self.item['assembly']} has an invalid run or count.", message)
