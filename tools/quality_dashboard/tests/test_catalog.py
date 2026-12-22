import contextlib
import copy
import io
import json

from tools.coverage import evidence
from tools.quality_dashboard import catalog, comparison
from tools.release_lines import attestation, qualification
from tools.release_lines.tests.test_evidence_binding import VERSION
from tools.release_publication.tests.test_evidence_assets import EvidenceAssetTestCase

REPOSITORY = "doka-labs/Example"


class Releases:
    """A fake of the release listing, the asset listing and the asset download of one repository."""

    def __init__(self):
        self.releases, self.assets, self.content, self.verified = [], {}, {}, []

    def add(self, tag, files=None, draft=False):
        identity = len(self.releases) + 1
        self.releases.append({"id": identity, "tag_name": tag, "draft": draft,
                              "published_at": "2026-12-01T00:00:00Z"})
        self.assets[identity] = []
        for name, data in (files or {}).items():
            asset = len(self.content) + 100
            self.content[asset] = data
            self.assets[identity].append({"id": asset, "name": name, "size": len(data)})

    def request(self, route, *arguments, **options):
        if "/assets" in route:
            return self.assets[int(route.split("/releases/")[1].split("/")[0])]

        return self.releases if route.endswith("page=1") else []

    def download(self, repository, asset):
        return self.content[asset["id"]]

    def verify(self, subject, repository, predicate_type, **options):
        self.verified.append((subject.name, options["source_digest"], options["source_ref"]))
        return []


# WHY: GitHub turns a "::notice::" line of the test log into an annotation of the run, so the tests capture it.
SUM_NOTICE = (f"::notice::v{VERSION}: the test counts are the sum over the runs: "
              "The artifact list of the run has no artifacts field.\n")


class CatalogTestCase(EvidenceAssetTestCase):
    def setUp(self):
        super().setUp()
        self.fake = Releases()

    def files(self, manifest=None):
        return {"candidate.json": json.dumps(manifest or self.manifest).encode("ascii"),
                "coverage-evidence.json": (self.directory / "coverage-evidence.json").read_bytes(),
                "quality-evidence.json": (self.directory / "quality-evidence.json").read_bytes()}

    def build(self):
        return catalog.build(self.fake, REPOSITORY, verify=self.fake.verify, download=self.fake.download)

    def failure(self):
        with self.assertRaises(catalog.CatalogError) as raised:
            self.build()

        return str(raised.exception)


class BuildTests(CatalogTestCase):
    def test_manifest_with_non_integer_version_cannot_supply_evidence(self):
        # Arrange
        self.fake.add(f"v{VERSION}", self.files({**self.manifest, "schemaVersion": 1.0}))

        # Act
        message = self.failure()

        # Assert
        self.assertIn("schemaVersion", message)
        self.assertEqual([], self.fake.verified)

    def test_release_with_evidence_is_read_and_verified_against_its_manifest(self):
        # Arrange
        self.fake.add(f"v{VERSION}", self.files())

        # Act
        with contextlib.redirect_stdout(io.StringIO()) as output:
            entries = self.build()

        # Assert
        self.assertEqual(SUM_NOTICE, output.getvalue())
        self.assertEqual(
            ([f"v{VERSION}"], "passed", [("candidate.json", self.manifest["commit"], "refs/heads/main")]),
            ([entry["tag"] for entry in entries], entries[0]["evidence"]["coverage"]["evaluation"]["status"],
             self.fake.verified))

    def attesting(self, entries):
        """Verify like the fake, and return the candidate's run and a qualification with the given result files."""
        def verify(subject, repository, predicate_type, **options):
            self.fake.verify(subject, repository, predicate_type, **options)
            predicate = {"commit": self.manifest["commit"], "version": self.manifest["version"],
                         "snapshot": {"qualificationOnly": False},
                         "tests": [{"assembly": "Doka.Core.Tests", "trx": entries}]}
            return [{"runId": 100001, "attempt": 1,
                     "predicate": predicate if predicate_type == attestation.RELEASE_QUALIFICATION else {}}]

        return verify

    def test_runs_come_from_the_attested_qualification_of_the_candidate_run(self):
        # Arrange
        self.fake.add(f"v{VERSION}", self.files())
        verify = self.attesting([{"file": "unit.trx", "sha256": "d" * 64, "run": "test-results-unit", "passed": 9,
                                  "skipped": 1}])

        # Act
        entries = catalog.build(self.fake, REPOSITORY, verify=verify, download=self.fake.download)

        # Assert
        self.assertEqual([{"file": "unit.trx", "sha256": "d" * 64, "run": "test-results-unit", "passed": 9,
                           "skipped": 1}], entries[0]["evidence"]["quality"]["tests"][0]["results"])

    def test_release_qualified_before_the_runs_were_recorded_keeps_the_sum_without_its_artifacts(self):
        # Arrange
        self.fake.add(f"v{VERSION}", self.files())
        verify = self.attesting([{"file": "unit.trx", "sha256": "d" * 64}])

        # Act
        with contextlib.redirect_stdout(io.StringIO()) as output:
            entries = catalog.build(self.fake, REPOSITORY, verify=verify, download=self.fake.download)

        # Assert
        self.assertEqual(SUM_NOTICE, output.getvalue())
        self.assertEqual(([{"file": "unit.trx", "sha256": "d" * 64}], (9, 1)),
                         (entries[0]["evidence"]["quality"]["tests"][0]["results"],
                          (entries[0]["evidence"]["quality"]["tests"][0]["passed"],
                           entries[0]["evidence"]["quality"]["tests"][0]["skipped"])))

    def test_releases_are_ordered_by_version_precedence(self):
        # Arrange
        for tag in ("v1.10.0", "v1.2.0", "v1.10.0-rc.1"):
            self.fake.add(tag)

        # Act
        tags = [entry["tag"] for entry in self.build()]

        # Assert
        self.assertEqual(["v1.2.0", "v1.10.0-rc.1", "v1.10.0"], tags)

    def test_release_without_a_manifest_is_a_gap(self):
        # Arrange
        self.fake.add("v1.0.0", {"notes.txt": b"x"})

        # Act
        entries = self.build()

        # Assert
        self.assertEqual([None], [entry["evidence"] for entry in entries])

    def test_release_whose_manifest_names_no_evidence_is_a_gap(self):
        # Arrange
        earlier = {name: value for name, value in self.manifest.items() if name != "evidence"}
        self.fake.add(f"v{VERSION}", {"candidate.json": json.dumps(earlier).encode("ascii")})

        # Act
        entries = self.build()

        # Assert
        self.assertEqual(([None], []), ([entry["evidence"] for entry in entries], self.fake.verified))

    def test_draft_and_foreign_tags_are_left_out(self):
        # Arrange
        self.fake.add("v2.0.0", draft=True)
        self.fake.add("nightly")
        self.fake.add("v1.0.0")

        # Act
        tags = [entry["tag"] for entry in self.build()]

        # Assert
        self.assertEqual(["v1.0.0"], tags)

    def test_evidence_asset_with_other_bytes_than_the_manifest_fails(self):
        # Arrange
        files = self.files()
        files["coverage-evidence.json"] = files["coverage-evidence.json"].replace(b"true", b"false", 1)
        self.fake.add(f"v{VERSION}", files)

        # Act
        message = self.failure()

        # Assert
        self.assertEqual(f"v{VERSION}: the evidence cannot be verified: The asset coverage-evidence.json differs "
                         "from the candidate manifest.", message)

    def test_missing_evidence_asset_fails(self):
        # Arrange
        files = self.files()
        del files["quality-evidence.json"]
        self.fake.add(f"v{VERSION}", files)

        # Act
        message = self.failure()

        # Assert
        self.assertEqual(f"v{VERSION}: the evidence cannot be verified: The asset quality-evidence.json is missing.",
                         message)

    def test_manifest_of_another_release_fails(self):
        # Arrange
        self.fake.add("v9.9.9", self.files())

        # Act
        message = self.failure()

        # Assert
        self.assertEqual("v9.9.9: the evidence cannot be verified: candidate.json belongs to another release.",
                         message)

    def test_two_releases_with_one_tag_fail(self):
        # Arrange
        self.fake.add("v1.0.0")
        self.fake.add("v1.0.0")

        # Act
        message = self.failure()

        # Assert
        self.assertEqual("Two releases carry the tag v1.0.0.", message)


def measured(document, covered, total):
    """Return a copy of a coverage document whose one assembly finding has other line counters."""
    changed = copy.deepcopy(document)
    changed["evaluation"]["findings"][0]["lines"] = {"covered": covered, "total": total}
    return changed


class ComparisonTests(CatalogTestCase):
    FLOORS = {"maximumLineDropPercentagePoints": 1, "maximumBranchDropPercentagePoints": 1}

    def setUp(self):
        super().setUp()
        self.head = evidence.parse((self.directory / "coverage-evidence.json").read_bytes())

    def test_measurement_without_a_baseline_is_unavailable(self):
        # Arrange
        head = self.head

        # Act
        result = comparison.compare(None, head, self.FLOORS)

        # Assert
        self.assertEqual(("unavailable", []), (result["status"], result["problems"]))

    def test_drop_beyond_the_threshold_is_a_problem(self):
        # Arrange
        base = measured(self.head, 9, 10)

        # Act
        result = comparison.compare(base, measured(self.head, 8, 10), self.FLOORS)

        # Assert
        self.assertEqual(["Line coverage dropped by 10.00 percentage points; at most 1.00 are allowed."],
                         result["problems"])

    def test_drop_within_the_threshold_passes(self):
        # Arrange
        base = measured(self.head, 900, 1000)

        # Act
        result = comparison.compare(base, measured(self.head, 895, 1000), self.FLOORS)

        # Assert
        self.assertEqual(([], -0.5), (result["problems"], round(result["lines"], 6)))

    def test_drop_of_exactly_the_threshold_passes(self):
        # Arrange
        floors = {"maximumLineDropPercentagePoints": 0.1, "maximumBranchDropPercentagePoints": 1}
        base = measured(self.head, 902, 1000)

        # Act
        result = comparison.compare(base, measured(self.head, 901, 1000), floors)

        # Assert
        self.assertEqual(([], True), (result["problems"], 100 * 902 / 1000 - 100 * 901 / 1000 > 0.1))

    def test_drop_one_line_beyond_the_threshold_is_a_problem(self):
        # Arrange
        floors = {"maximumLineDropPercentagePoints": 0.1, "maximumBranchDropPercentagePoints": 1}
        base = measured(self.head, 902, 1000)

        # Act
        result = comparison.compare(base, measured(self.head, 900, 1000), floors)

        # Assert
        self.assertEqual(["Line coverage dropped by 0.20 percentage points; at most 0.10 are allowed."],
                         result["problems"])

    def test_rise_is_a_positive_delta(self):
        # Arrange
        base = measured(self.head, 5, 10)

        # Act
        result = comparison.compare(base, measured(self.head, 8, 10), self.FLOORS)

        # Assert
        self.assertEqual(30.0, round(result["lines"], 6))

    def test_drop_without_a_regression_block_is_only_reported(self):
        # Arrange
        base = measured(self.head, 9, 10)

        # Act
        result = comparison.compare(base, measured(self.head, 1, 10), None)

        # Assert
        self.assertEqual(("comparable", []), (result["status"], result["problems"]))

    def test_other_assemblies_than_the_baseline_are_not_enforced(self):
        # Arrange
        base = measured(self.head, 10, 10)
        base["evaluation"]["findings"][0]["assembly"] = "Doka.Other"

        # Act
        result = comparison.compare(base, measured(self.head, 1, 10), self.FLOORS)

        # Assert
        self.assertEqual(("changed-scope", None, []), (result["status"], result["lines"], result["problems"]))

    def test_totals_weigh_assemblies_by_their_lines(self):
        # Arrange
        document = measured(self.head, 90, 100)
        second = copy.deepcopy(document["evaluation"]["findings"][0])
        second.update({"assembly": "Doka.Small", "lines": {"covered": 0, "total": 10}})
        document["evaluation"]["findings"].append(second)

        # Act
        totals = comparison.totals(document)

        # Assert
        self.assertEqual({"covered": 90, "total": 110}, totals["lines"])


class RegressionCheckTests(CatalogTestCase):
    FLOORS = {"maximumLineDropPercentagePoints": 1, "maximumBranchDropPercentagePoints": 1}

    def check(self, version="1.5.0"):
        head = evidence.parse((self.directory / "coverage-evidence.json").read_bytes())
        policy = {**head["policy"]["snapshot"], "regression": self.FLOORS}
        return qualification.check_regression(self.fake, REPOSITORY, measured(head, 1, 10), policy, version=version,
                                              line="refs/heads/main", verify=self.fake.verify,
                                              download=self.fake.download)

    def test_first_release_of_a_line_has_no_baseline(self):
        # Arrange
        self.fake.add("v1.0.0")

        # Act
        result = self.check()

        # Assert
        self.assertEqual((None, "unavailable"), (result["baseline"], result["status"]))

    def test_regression_against_the_previous_release_fails_the_qualification(self):
        # Arrange
        self.fake.add(f"v{VERSION}", self.files())

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            self.check()

        # Assert
        self.assertEqual(f"Coverage regressed against v{VERSION}: Line coverage dropped by 40.00 percentage points; "
                         "at most 1.00 are allowed.", str(raised.exception))

    def test_higher_release_is_no_baseline(self):
        # Arrange
        self.fake.add(f"v{VERSION}", self.files())

        # Act
        result = self.check(version="1.0.0")

        # Assert
        self.assertIsNone(result["baseline"])

    def test_unverifiable_baseline_fails_the_qualification(self):
        # Arrange
        files = self.files()
        del files["coverage-evidence.json"]
        self.fake.add(f"v{VERSION}", files)

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            self.check()

        # Assert
        self.assertIn("Cannot read the baseline of the regression check", str(raised.exception))
