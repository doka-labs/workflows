import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools.coverage import coverage

NOW = 1_800_000_000


def report(lines, assembly="Doka.Core", class_name="Doka.Core.Thing", source="/w/src/Core/Thing.cs", timestamp=NOW,
           roots=()):
    body = "".join(f'<line number="{number}" hits="{hits}"'
                   + (f' condition-coverage="50% ({cov}/{tot})"' if tot else "") + " />"
                   for number, hits, cov, tot in lines)
    sources = "".join(f"<source>{root}</source>" for root in roots)
    return (f'<?xml version="1.0"?><coverage timestamp="{timestamp}">'
            + (f"<sources>{sources}</sources>" if roots else "")
            + f'<packages><package name="{assembly}"><classes>'
            f'<class name="{class_name}" filename="{source}"><lines>{body}</lines></class></classes></package>'
            "</packages></coverage>")


def policy(line=80, branch=50, critical=(), max_age=None, patch=None, regression=None):
    return {"schemaVersion": 1, "evidenceMaxAgeSeconds": max_age,
            "assemblies": [{"name": "Doka.Core", "minimumLinePercent": line, "minimumBranchPercent": branch}],
            "criticalClasses": [{"assembly": "Doka.Core", "name": name, "minimumLinePercent": floor,
                                 "minimumBranchPercent": None} for name, floor in critical],
            "patch": patch, "regression": regression}


class CoverageTests(unittest.TestCase):
    def verify(self, reports, value, shipped=("Doka.Core",), checkout_roots=()):
        with tempfile.TemporaryDirectory() as directory:
            for index, text in enumerate(reports):
                Path(directory, f"r{index}.cobertura.xml").write_text(text, encoding="utf-8")

            return coverage.verify(Path(directory), value, list(shipped), now=NOW, checkout_roots=checkout_roots)

    def failure(self, reports, value, shipped=("Doka.Core",)):
        with self.assertRaises(coverage.CoverageError) as raised:
            self.verify(reports, value, shipped)

        return str(raised.exception)

    def test_reports_from_two_projects_merge_by_line(self):
        # Arrange
        first = report([(1, 1, 1, 2), (2, 0, 0, 0)], source="/a/src/Core/Thing.cs")
        second = report([(1, 0, 2, 2), (2, 1, 0, 0)], source="/b/src/Core/Thing.cs")

        # Act
        summary = self.verify([first, second], policy(line=100, branch=100), checkout_roots=("/a", "/b"))

        # Assert
        self.assertEqual(["Doka.Core: lines 2/2 (100.00%), branches 2/2 (100.00%)"], summary)

    def test_file_names_relative_to_different_source_roots_merge_by_line(self):
        # Arrange
        alone = report([(1, 1, 0, 0), (2, 0, 0, 0)], source="Thing.cs", roots=["/w/src/Core"])
        together = report([(1, 0, 0, 0), (2, 1, 0, 0)], source="Core/Thing.cs", roots=["/w/src/"])

        # Act
        summary = self.verify([alone, together], policy(line=100, branch=None))

        # Assert
        self.assertEqual(["Doka.Core: lines 2/2 (100.00%), branches 0/0 (0.00%)"], summary)

    def test_distinct_files_with_the_same_suffix_do_not_merge(self):
        # Arrange
        first = report([(1, 1, 0, 0)], source="/w/src/Core/Thing.cs")
        second = report([(1, 0, 0, 0)], source="/w/tests/fixture/src/Core/Thing.cs")

        # Act
        summary = self.verify([first, second], policy(line=50, branch=None))

        # Assert
        self.assertEqual(["Doka.Core: lines 1/2 (50.00%), branches 0/0 (0.00%)"], summary)

    def test_absolute_filename_does_not_inherit_a_source_root(self):
        # Arrange
        first = report([(1, 1, 0, 0), (2, 0, 0, 0)], source="C:/checkout/src/Core/Thing.cs", roots=["D:/another/"])
        second = report([(1, 0, 0, 0), (2, 1, 0, 0)], source=r"C:\checkout\src\Core\Thing.cs")

        # Act
        summary = self.verify([first, second], policy(line=100, branch=None))

        # Assert
        self.assertEqual(["Doka.Core: lines 2/2 (100.00%), branches 0/0 (0.00%)"], summary)

    def test_several_source_roots_fail(self):
        # Arrange
        reports = [report([(1, 1, 0, 0)], source="Core/Thing.cs", roots=["C:/w/src/", "D:/w/src/"])]

        # Act
        message = self.failure(reports, policy(line=50, branch=None))

        # Assert
        self.assertIn("several source roots", message)

    def test_line_floor_is_enforced(self):
        # Arrange
        reports = [report([(1, 1, 0, 0), (2, 0, 0, 0)])]

        # Act
        message = self.failure(reports, policy(line=80, branch=None))

        # Assert
        self.assertIn("line coverage 50.00% is below 80.00%", message)

    def test_branches_without_branch_floor_fail(self):
        # Arrange
        reports = [report([(1, 1, 1, 2)])]

        # Act
        message = self.failure(reports, policy(line=50, branch=None))

        # Assert
        self.assertIn("declares no branch floor", message)

    def test_empty_report_fails(self):
        # Arrange
        reports = [report([(1, 1, 0, 0)]), '<?xml version="1.0"?><coverage><packages /></coverage>']

        # Act
        message = self.failure(reports, policy(line=50, branch=None))

        # Assert
        self.assertIn("empty or invalid Cobertura report", message)

    def test_shipped_assembly_without_threshold_fails(self):
        # Arrange
        reports = [report([(1, 1, 0, 0)])]

        # Act
        message = self.failure(reports, policy(line=50, branch=None), shipped=("Doka.Core", "Doka.Other"))

        # Assert
        self.assertIn("without a coverage threshold: Doka.Other", message)

    def test_assembly_without_executed_lines_fails(self):
        # Arrange
        reports = [report([(1, 0, 0, 0)])]

        # Act
        message = self.failure(reports, policy(line=1, branch=None))

        # Assert
        self.assertIn("has no executed lines", message)

    def test_critical_class_floor_is_enforced(self):
        # Arrange
        reports = [report([(1, 1, 0, 0), (2, 1, 0, 0), (3, 0, 0, 0)])]

        # Act
        message = self.failure(reports, policy(line=50, branch=None, critical=[("Doka.Core.Thing", 98)]))

        # Assert
        self.assertIn("critical class Doka.Core.Thing line coverage 66.67% is below 98.00%", message)

    def test_generated_class_of_a_critical_class_counts_toward_its_floor(self):
        for generated in ("Doka.Core.Thing/<RunAsync>d__2", "Doka.Core.Thing.<RunAsync>d__2",
                          "Doka.Core.Thing/<RunAsync>d__2`1", "Doka.Core.Thing/<Doka-Core-IThing<T>-RunAsync>d__2",
                          "Doka.Core.Thing/<<RunAsync>g__Step|2_0>d"):
            with self.subTest(generated=generated):
                # Arrange
                name = generated.replace("<", "&lt;").replace(">", "&gt;")
                reports = [report([(1, 1, 0, 0)]), report([(5, 0, 0, 0)], class_name=name)]

                # Act
                message = self.failure(reports, policy(line=50, branch=None, critical=[("Doka.Core.Thing", 98)]))

                # Assert
                self.assertEqual("critical class Doka.Core.Thing line coverage 50.00% is below 98.00%.", message)

    def test_other_class_does_not_count_toward_a_critical_class(self):
        for other in ("Doka.Core.Thing2", "Doka.Core.Thing`1", "Doka.Core.Thing/Nested", "Doka.Core.Thing.Nested",
                      "Doka.Core.Thing/Nested/&lt;RunAsync&gt;d__2", "Doka.Core.Thing2/&lt;RunAsync&gt;d__2"):
            with self.subTest(other=other):
                # Arrange
                reports = [report([(1, 1, 0, 0)]), report([(5, 0, 0, 0)], class_name=other)]

                # Act
                summary = self.verify(reports, policy(line=50, branch=None, critical=[("Doka.Core.Thing", 98)]))

                # Assert
                self.assertEqual("critical class Doka.Core.Thing: lines 1/1 (100.00%), branches 0/0 (0.00%)",
                                 summary[1])

    def test_critical_class_with_only_generated_classes_is_measured(self):
        # Arrange
        reports = [report([(1, 1, 0, 0)], class_name="Doka.Core.Thing/&lt;RunAsync&gt;d__2")]

        # Act
        summary = self.verify(reports, policy(line=50, branch=None, critical=[("Doka.Core.Thing", 98)]))

        # Assert
        self.assertEqual("critical class Doka.Core.Thing: lines 1/1 (100.00%), branches 0/0 (0.00%)", summary[1])

    def test_old_report_fails_when_age_is_bounded(self):
        # Arrange
        reports = [report([(1, 1, 0, 0)], timestamp=NOW - 7200)]

        # Act
        message = self.failure(reports, policy(line=50, branch=None, max_age=3600))

        # Assert
        self.assertIn("older than 3600 seconds", message)

    def test_future_report_fails(self):
        # Arrange
        reports = [report([(1, 1, 0, 0)], timestamp=NOW + 600)]

        # Act
        message = self.failure(reports, policy(line=50, branch=None, max_age=3600))

        # Assert
        self.assertIn("no valid timestamp", message)


class PolicyTests(unittest.TestCase):
    def test_policy_readers_require_integer_schema_version_one(self):
        for reader in (coverage.parse_policy, coverage.base_thresholds):
            for version in (True, 1.0, "1", None, 2):
                with self.subTest(reader=reader.__name__, version=version):
                    # Arrange
                    data = json.dumps({**policy(), "schemaVersion": version})

                    # Act
                    with self.assertRaises(coverage.CoverageError) as raised:
                        reader(data)

                    # Assert
                    self.assertIn("must use schemaVersion 1", str(raised.exception))

    def load(self, value):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "coverage-policy.json")
            path.write_text(json.dumps(value), encoding="utf-8")
            return coverage.load_policy(path)

    def test_zero_branch_floor_fails(self):
        # Arrange
        value = policy(line=80, branch=0)

        # Act
        with self.assertRaises(coverage.CoverageError) as raised:
            self.load(value)

        # Assert
        self.assertIn("null or above 0", str(raised.exception))

    def test_critical_class_of_unknown_assembly_fails(self):
        # Arrange
        value = policy()
        value["criticalClasses"] = [{"assembly": "Other", "name": "X", "minimumLinePercent": 90,
                                     "minimumBranchPercent": None}]

        # Act
        with self.assertRaises(coverage.CoverageError) as raised:
            self.load(value)

        # Assert
        self.assertIn("belong to a policy assembly", str(raised.exception))


class PolicyBlockTests(unittest.TestCase):
    def failure(self, value):
        with self.assertRaises(coverage.CoverageError) as raised:
            coverage.parse_policy(json.dumps(value))

        return str(raised.exception)

    def test_policy_with_both_blocks_is_accepted(self):
        # Arrange
        value = policy(patch={"minimumLinePercent": 80, "minimumBranchPercent": 70},
                       regression={"maximumLineDropPercentagePoints": 0, "maximumBranchDropPercentagePoints": 1.5})

        # Act
        parsed = coverage.parse_policy(json.dumps(value))

        # Assert
        self.assertEqual(value, parsed)

    def test_policy_without_the_patch_field_fails(self):
        # Arrange
        value = policy()
        del value["patch"]

        # Act
        message = self.failure(value)

        # Assert
        self.assertIn("with exactly: assemblies, criticalClasses, evidenceMaxAgeSeconds, patch, regression", message)

    def test_null_inside_a_patch_block_fails(self):
        # Arrange
        value = policy(patch={"minimumLinePercent": 80, "minimumBranchPercent": None})

        # Act
        message = self.failure(value)

        # Assert
        self.assertIn("patch minimumBranchPercent must be above 0 and at most 100.", message)

    def test_zero_patch_floor_fails(self):
        # Arrange
        value = policy(patch={"minimumLinePercent": 0, "minimumBranchPercent": 70})

        # Act
        message = self.failure(value)

        # Assert
        self.assertIn("patch minimumLinePercent must be above 0 and at most 100.", message)

    def test_negative_regression_drop_fails(self):
        # Arrange
        value = policy(regression={"maximumLineDropPercentagePoints": -1, "maximumBranchDropPercentagePoints": 0})

        # Act
        message = self.failure(value)

        # Assert
        self.assertIn("regression maximumLineDropPercentagePoints must be from 0 to 100.", message)

    def test_regression_block_with_another_field_fails(self):
        # Arrange
        value = policy(regression={"maximumLineDropPercentagePoints": 1, "maximumBranchDropPercentagePoints": 1,
                                   "mode": "enforce"})

        # Act
        message = self.failure(value)

        # Assert
        self.assertIn("regression must be null or contain exactly", message)

    def test_repeated_name_fails(self):
        # Arrange
        text = json.dumps(policy()).replace('"patch": null', '"patch": null, "patch": null')

        # Act
        with self.assertRaises(coverage.CoverageError) as raised:
            coverage.parse_policy(text)

        # Assert
        self.assertIn("repeats the name patch", str(raised.exception))


class FakeApi:
    """Answers the branch and contents requests of read_base_policy from a branch state and file bytes."""

    def __init__(self, content=None, protected=True):
        self.content, self.protected, self.routes = content, protected, []

    def request(self, route, *arguments, **options):
        import base64
        import hashlib

        from tools.release_lines.github import GitHubError

        self.routes.append(route)
        if "/branches/" in route:
            return {"name": "main", "protected": self.protected, "commit": {"sha": "a" * 40}}

        if self.content is None:
            raise GitHubError("GitHub request returned an unsuccessful HTTP status.", code="github_http_error",
                              http_status=404)

        blob = hashlib.sha1(b"blob " + str(len(self.content)).encode("ascii") + b"\0" + self.content).hexdigest()
        return {"type": "file", "path": coverage.POLICY_PATH, "encoding": "base64", "sha": blob,
                "content": base64.b64encode(self.content).decode("ascii")}


class BaseThresholdTests(unittest.TestCase):
    def base(self, value):
        return coverage.base_thresholds(json.dumps(value))

    def test_floor_lowered_in_the_pull_request_keeps_the_value_of_the_base_branch(self):
        # Arrange
        own = policy(line=10, branch=10)

        # Act
        held = coverage.protect(own, self.base(policy(line=90, branch=80)))

        # Assert
        self.assertEqual({"name": "Doka.Core", "minimumLinePercent": 90, "minimumBranchPercent": 80},
                         held["assemblies"][0])

    def test_floor_raised_in_the_pull_request_takes_effect_before_the_merge(self):
        # Arrange
        own = policy(line=95)

        # Act
        held = coverage.protect(own, self.base(policy(line=90)))

        # Assert
        self.assertEqual(95, held["assemblies"][0]["minimumLinePercent"])

    def test_assembly_added_in_the_pull_request_uses_its_own_floor(self):
        # Arrange
        own = policy()
        own["assemblies"].append({"name": "Doka.New", "minimumLinePercent": 70, "minimumBranchPercent": None})

        # Act
        held = coverage.protect(own, self.base(policy()))

        # Assert
        self.assertEqual({"name": "Doka.New", "minimumLinePercent": 70, "minimumBranchPercent": None},
                         held["assemblies"][1])

    def test_assembly_removed_in_the_pull_request_is_not_required(self):
        # Arrange
        base = policy()
        base["assemblies"].append({"name": "Doka.Old", "minimumLinePercent": 70, "minimumBranchPercent": None})

        # Act
        held = coverage.protect(policy(), self.base(base))

        # Assert
        self.assertEqual(["Doka.Core"], [entry["name"] for entry in held["assemblies"]])

    def test_critical_class_floor_lowered_in_the_pull_request_keeps_the_value_of_the_base_branch(self):
        # Arrange
        own = policy(critical=[("Doka.Core.Thing", 50)])

        # Act
        held = coverage.protect(own, self.base(policy(critical=[("Doka.Core.Thing", 98)])))

        # Assert
        self.assertEqual(98, held["criticalClasses"][0]["minimumLinePercent"])

    def test_first_branch_floor_of_a_critical_class_applies_to_its_generated_branches_in_the_pull_request(self):
        for covered, total, floor, status in ((3, 4, None, "failed"), (3, 4, 75, "passed"),
                                              (3, 4, 76, "failed"), (0, 0, 75, "failed")):
            with self.subTest(branches=total, floor=floor):
                # Arrange
                base = self.base(policy(critical=[("Doka.Core.Thing", 98)]))
                own = policy(critical=[("Doka.Core.Thing", 50)])
                own["criticalClasses"][0]["minimumBranchPercent"] = floor
                merged = {"Doka.Core": {
                    ("Thing.cs", "Doka.Core.Thing", 1): coverage.Line(True),
                    ("Thing.cs", "Doka.Core.Thing/<RunAsync>d__2", 2): coverage.Line(True, covered, total),
                }}

                # Act
                held = coverage.retain(coverage.protect(own, base), base, merged)
                finding = coverage.evaluate(merged, held, ["Doka.Core"])["findings"][1]

                # Assert
                self.assertEqual((98, floor, status),
                                 (finding["minimumLinePercent"], finding["minimumBranchPercent"], finding["status"]))

    def test_critical_class_keeps_null_or_the_higher_numeric_floor(self):
        for floor, expected in ((None, None), (50, 90), (100, 100)):
            with self.subTest(floor=floor):
                # Arrange
                base = policy(critical=[("Doka.Core.Thing", 98)])
                base["criticalClasses"][0]["minimumBranchPercent"] = 90
                own = policy(critical=[("Doka.Core.Thing", 98)])
                own["criticalClasses"][0]["minimumBranchPercent"] = floor

                # Act
                held = coverage.protect(own, self.base(base))

                # Assert
                self.assertEqual(expected, held["criticalClasses"][0]["minimumBranchPercent"])

    def test_age_bound_removed_in_the_pull_request_keeps_the_value_of_the_base_branch(self):
        # Arrange
        own = policy(max_age=None)

        # Act
        held = coverage.protect(own, self.base(policy(max_age=600)))

        # Assert
        self.assertEqual(600, held["evidenceMaxAgeSeconds"])

    def test_patch_block_removed_in_the_pull_request_keeps_the_value_of_the_base_branch(self):
        # Arrange
        block = {"minimumLinePercent": 80, "minimumBranchPercent": 70}

        # Act
        held = coverage.protect(policy(patch=None), self.base(policy(patch=block)))

        # Assert
        self.assertEqual(block, held["patch"])

    def test_base_branch_without_the_new_blocks_leaves_the_patch_block_of_the_pull_request(self):
        # Arrange
        block = {"minimumLinePercent": 80, "minimumBranchPercent": 70}
        base = policy(line=90)
        del base["patch"], base["regression"]

        # Act
        held = coverage.protect(policy(line=10, patch=block), self.base(base))

        # Assert
        self.assertEqual((block, 90), (held["patch"], held["assemblies"][0]["minimumLinePercent"]))

    def test_regression_block_is_not_taken_from_the_base_branch(self):
        # Arrange
        block = {"maximumLineDropPercentagePoints": 1, "maximumBranchDropPercentagePoints": 1}

        # Act
        held = coverage.protect(policy(regression=None), self.base(policy(regression=block)))

        # Assert
        self.assertIsNone(held["regression"])

    def test_pull_request_without_a_policy_on_the_base_branch_keeps_its_own(self):
        # Arrange
        own = policy(line=10)

        # Act
        held = coverage.protect(own, None)

        # Assert
        self.assertEqual(own, held)

    def test_invalid_floor_on_the_base_branch_fails(self):
        # Arrange
        base = policy(line=0)

        # Act
        with self.assertRaises(coverage.CoverageError) as raised:
            self.base(base)

        # Assert
        self.assertIn("minimumLinePercent must be above 0", str(raised.exception))

    def test_policy_is_read_at_the_head_of_the_protected_base_branch(self):
        # Arrange
        api = FakeApi(json.dumps(policy(line=90)).encode("utf-8"))

        # Act
        base = coverage.read_base_policy(api, "doka-labs/Example", "refs/heads/main")

        # Assert
        self.assertEqual((90, f"repos/doka-labs/Example/contents/.github/coverage-policy.json?ref={'a' * 40}"),
                         (base["assemblies"][0]["minimumLinePercent"], api.routes[1]))

    def test_base_branch_without_a_policy_file_gives_no_thresholds(self):
        # Arrange
        api = FakeApi(None)

        # Act
        base = coverage.read_base_policy(api, "doka-labs/Example", "refs/heads/main")

        # Assert
        self.assertIsNone(base)

    def test_unprotected_base_branch_fails(self):
        # Arrange
        api = FakeApi(json.dumps(policy()).encode("utf-8"), protected=False)

        # Act
        with self.assertRaises(coverage.CoverageError) as raised:
            coverage.read_base_policy(api, "doka-labs/Example", "refs/heads/main")

        # Assert
        self.assertIn("refs/heads/main is not protected", str(raised.exception))


class RetainTests(unittest.TestCase):
    MEASURED = {"Doka.Core": {("src/Core/Thing.cs", "Doka.Core.Thing", 1): coverage.Line(True)}}

    def base(self, value):
        return coverage.base_thresholds(json.dumps(value))

    def test_critical_class_dropped_from_the_policy_keeps_its_floor_while_it_is_measured(self):
        # Arrange
        base = self.base(policy(critical=[("Doka.Core.Thing", 98)]))

        # Act
        held = coverage.retain(policy(), base, self.MEASURED)

        # Assert
        self.assertEqual([{"assembly": "Doka.Core", "name": "Doka.Core.Thing", "minimumLinePercent": 98,
                           "minimumBranchPercent": None}], held["criticalClasses"])

    def test_critical_class_that_is_no_longer_measured_can_be_dropped(self):
        # Arrange
        base = self.base(policy(critical=[("Doka.Core.Gone", 98)]))

        # Act
        held = coverage.retain(policy(), base, self.MEASURED)

        # Assert
        self.assertEqual([], held["criticalClasses"])

    def test_dropped_critical_class_keeps_its_floor_while_only_its_generated_classes_are_measured(self):
        # Arrange
        base = self.base(policy(critical=[("Doka.Core.Thing", 98)]))
        merged = {"Doka.Core": {("src/Core/Thing.cs", "Doka.Core.Thing/<RunAsync>d__2", 1): coverage.Line(True)}}

        # Act
        held = coverage.retain(policy(), base, merged)

        # Assert
        self.assertEqual(["Doka.Core.Thing"], [entry["name"] for entry in held["criticalClasses"]])

    def test_assembly_dropped_from_the_policy_keeps_its_floors_while_it_is_measured(self):
        # Arrange
        base = policy()
        base["assemblies"].append({"name": "Doka.More", "minimumLinePercent": 70, "minimumBranchPercent": None})
        measured = {**self.MEASURED, "Doka.More": {("src/More/More.cs", "Doka.More.More", 1): coverage.Line(True)}}

        # Act
        held = coverage.retain(policy(), self.base(base), measured)

        # Assert
        self.assertEqual(["Doka.Core", "Doka.More"], [entry["name"] for entry in held["assemblies"]])

    def test_assembly_that_is_no_longer_measured_can_be_dropped(self):
        # Arrange
        base = policy()
        base["assemblies"].append({"name": "Doka.Old", "minimumLinePercent": 70, "minimumBranchPercent": None})

        # Act
        held = coverage.retain(policy(), self.base(base), self.MEASURED)

        # Assert
        self.assertEqual(["Doka.Core"], [entry["name"] for entry in held["assemblies"]])

    def test_dropped_floor_of_a_measured_class_still_fails_the_gate(self):
        # Arrange
        merged = {"Doka.Core": {("src/Core/Thing.cs", "Doka.Core.Thing", 1): coverage.Line(True),
                                ("src/Core/Thing.cs", "Doka.Core.Thing", 2): coverage.Line(False)}}
        held = coverage.retain(policy(line=50, branch=None), self.base(policy(line=50, branch=None,
                                                                            critical=[("Doka.Core.Thing", 98)])),
                               merged)

        # Act
        result = coverage.evaluate(merged, held, ["Doka.Core"])

        # Assert
        self.assertEqual(["critical class Doka.Core.Thing line coverage 50.00% is below 98.00%."],
                         result["findings"][1]["problems"])

    def test_pull_request_without_a_policy_on_the_base_branch_keeps_its_own(self):
        # Arrange
        own = policy()

        # Act
        held = coverage.retain(own, None, self.MEASURED)

        # Assert
        self.assertEqual(own, held)


class BranchFloorTransitionTests(unittest.TestCase):
    """Runs the gate for every branch floor on main, in the pull request and every kind of measurement."""

    ABSENT = "absent"

    # The measured branches of the subject: none, 90 percent and 60 percent covered.
    MEASURED = ((0, 0), (9, 10), (6, 10))

    # (floor on main, floor in the pull request) -> whether the gate passes for each entry of MEASURED.
    EXPECTED = {
        (ABSENT, ABSENT): (True, True, True),
        (ABSENT, None): (True, False, False),
        (ABSENT, 50): (False, True, True),
        (ABSENT, 80): (False, True, False),
        (ABSENT, 95): (False, False, False),
        (None, ABSENT): (True, False, False),
        (None, None): (True, False, False),
        (None, 50): (False, True, True),
        (None, 80): (False, True, False),
        (None, 95): (False, False, False),
        (80, ABSENT): (False, True, False),
        (80, None): (True, False, False),
        (80, 50): (False, True, False),
        (80, 80): (False, True, False),
        (80, 95): (False, False, False),
    }

    def document(self, kind, floor):
        # Doka.Other has the same entry on both sides and passes, so only the subject decides the result.
        value = policy(line=1, branch=1)
        value["assemblies"][0]["name"] = "Doka.Other"

        if floor != self.ABSENT and kind == "assembly":
            value["assemblies"].append({"name": "Doka.Core", "minimumLinePercent": 90, "minimumBranchPercent": floor})
        elif floor != self.ABSENT:
            value["criticalClasses"].append({"assembly": "Doka.Other", "name": "Doka.Other.Thing",
                                             "minimumLinePercent": 90, "minimumBranchPercent": floor})

        return value

    def gate(self, kind, base, own, branches, *, context="pull-request", shipped=False, generated=False,
             line_floors=None):
        assembly = "Doka.Core" if kind == "assembly" else "Doka.Other"
        subject = f"{assembly}.Thing" + ("/&lt;Run&gt;d__1" if generated else "")
        previous = self.document(kind, base)
        proposed = self.document(kind, own)
        lines = [(1, 1, *branches)]

        if line_floors:
            entries = "assemblies" if kind == "assembly" else "criticalClasses"
            previous[entries][-1]["minimumLinePercent"], proposed[entries][-1]["minimumLinePercent"] = line_floors
            lines.extend((number, int(number < 10), 0, 0) for number in range(2, 11))

        api = FakeApi(json.dumps(previous).encode("utf-8"))

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "policy.json").write_text(json.dumps(proposed), encoding="utf-8")
            (root / "subject.cobertura.xml").write_text(
                report(lines, assembly=assembly, class_name=subject), encoding="utf-8")
            (root / "other.cobertura.xml").write_text(
                report([(1, 1, 2, 2)], assembly="Doka.Other", class_name="Doka.Other.Rest",
                       source="/w/src/Other/Rest.cs"), encoding="utf-8")

            arguments = ["--reports", directory, "--policy", str(root / "policy.json"), "--context", context]
            if context == "pull-request":
                arguments.extend(["--base-repository", "doka-labs/example", "--base-ref", "refs/heads/main"])
            elif context == "release-candidate":
                arguments.extend(["--release-version", "1.0.0"])

            if shipped:
                release = root / "release.json"
                release.write_text(json.dumps({"release": {"packages": [assembly]}}), encoding="utf-8")
                arguments.extend(["--release-policy", str(release)])

            errors = io.StringIO()
            with mock.patch("tools.release_lines.github.GitHub", return_value=api), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(errors):
                code = coverage.main(arguments)

        return code, errors.getvalue()

    def test_gate_result_of_every_branch_floor_transition(self):
        # Arrange
        for kind in ("assembly", "class"):
            for (base, own), results in self.EXPECTED.items():
                for branches, passes in zip(self.MEASURED, results, strict=True):
                    with self.subTest(kind=kind, base=base, own=own, branches=branches):
                        # Act
                        code, errors = self.gate(kind, base, own, branches)

                        # Assert
                        self.assertEqual(0 if passes else 1, code, errors)
                        self.assertEqual(passes, errors == "")
                        if not passes:
                            self.assertIn("branch", errors)

    def test_ninety_percent_line_coverage_is_checked_against_both_policies_only_in_the_pr(self):
        # Arrange
        cases = ((80, 95, 1, 1), (95, 80, 1, 0), (90, 90, 0, 0))

        for kind in ("assembly", "class"):
            for base, own, before, after in cases:
                for context in ("pull-request", "branch", "release-candidate"):
                    with self.subTest(kind=kind, context=context, base=base, own=own):
                        # Act
                        code, errors = self.gate(kind, None, None, (0, 0), context=context, line_floors=(base, own))

                        # Assert
                        self.assertEqual(before if context == "pull-request" else after, code, errors)
                        if code:
                            self.assertIn("line coverage 90.00% is below 95.00%", errors)

    def test_after_merge_only_the_merged_policy_applies(self):
        # Arrange
        for context in ("branch", "release-candidate"):
            for kind in ("assembly", "class"):
                for (base, own), results in self.EXPECTED.items():
                    merged_results = self.EXPECTED[self.ABSENT, own]
                    for branches, before, after in zip(self.MEASURED, results, merged_results, strict=True):
                        with self.subTest(context=context, kind=kind, base=base, own=own, branches=branches):
                            # Act
                            code, errors = self.gate(kind, base, own, branches, context=context)

                            # Assert
                            self.assertEqual(0 if after else 1, code, errors)
                            if before:
                                self.assertEqual(0, code, errors)

    def test_retained_entry_cannot_supply_a_missing_shipped_threshold(self):
        # Arrange
        for context in ("pull-request", "branch", "release-candidate"):
            with self.subTest(context=context):
                # Act
                code, errors = self.gate("assembly", 80, self.ABSENT, (9, 10), context=context, shipped=True)

                # Assert
                self.assertEqual(1, code)
                self.assertIn("Shipped assemblies without a coverage threshold: Doka.Core", errors)

    def test_null_rejects_even_fully_covered_generated_branches(self):
        # Arrange
        for context in ("pull-request", "branch", "release-candidate"):
            with self.subTest(context=context):
                # Act
                code, errors = self.gate("class", 80, None, (2, 2), context=context, generated=True)

                # Assert
                self.assertEqual(1, code)
                self.assertIn("critical class Doka.Other.Thing has instrumented branches", errors)

    def test_only_coverage_below_the_floor_of_main_leaves_a_pull_request_without_a_passing_floor(self):
        # Arrange
        floors = {own for _, own in self.EXPECTED}

        for kind in ("assembly", "class"):
            for base in (self.ABSENT, None, 80):
                for branches in self.MEASURED:
                    with self.subTest(kind=kind, base=base, branches=branches):
                        # Act
                        passing = [own for own in floors if self.gate(kind, base, own, branches)[0] == 0]

                        # Assert
                        self.assertEqual(base != 80 or branches != (6, 10), bool(passing))


class FloorBoundaryTests(unittest.TestCase):
    def test_gate_accepts_an_assembly_exactly_at_a_decimal_floor(self):
        # Arrange
        lines = [coverage.Line(index < 901) for index in range(1000)]

        # Act
        _, errors = coverage.measure("Doka.Core", lines, 90.1, None)

        # Assert
        self.assertEqual([], errors)

    def test_gate_rejects_an_assembly_one_line_below_a_decimal_floor(self):
        # Arrange
        lines = [coverage.Line(index < 900) for index in range(1000)]

        # Act
        _, errors = coverage.measure("Doka.Core", lines, 90.1, None)

        # Assert
        self.assertEqual(["Doka.Core line coverage 90.00% is below 90.10%."], errors)


class ReportNumberTests(unittest.TestCase):
    def failure(self, text):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "a.cobertura.xml").write_text(text, encoding="utf-8")
            with self.assertRaises(coverage.CoverageError) as raised:
                coverage.verify(Path(directory), policy(branch=None), ["Doka.Core"], now=NOW)

        return str(raised.exception)

    def test_hits_that_are_not_a_number_fail_with_the_report(self):
        # Arrange
        text = report([(1, "many", 0, 0)])

        # Act
        message = self.failure(text)

        # Assert
        self.assertEqual("a.cobertura.xml has an invalid hits value.", message)

    def test_line_number_zero_fails(self):
        # Arrange
        text = report([(0, 1, 0, 0)])

        # Act
        message = self.failure(text)

        # Assert
        self.assertEqual("a.cobertura.xml has an invalid line number value.", message)

    def test_timestamp_that_is_not_a_number_fails_with_the_report(self):
        # Arrange
        text = report([(1, 1, 0, 0)], timestamp="soon")

        # Act
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "a.cobertura.xml").write_text(text, encoding="utf-8")
            with self.assertRaises(coverage.CoverageError) as raised:
                coverage.verify(Path(directory), policy(branch=None, max_age=60), ["Doka.Core"], now=NOW)

        # Assert
        self.assertEqual("a.cobertura.xml has no valid timestamp.", str(raised.exception))


class ShippedAssemblyTests(unittest.TestCase):
    def read(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "release-policy.json")
            path.write_text(text, encoding="utf-8")
            return coverage.shipped_assemblies(path)

    def test_release_packages_are_the_shipped_assemblies(self):
        # Arrange
        text = json.dumps({"release": {"packages": ["Doka.Core"]}})

        # Act
        shipped = self.read(text)

        # Assert
        self.assertEqual(["Doka.Core"], shipped)

    def test_release_policy_without_packages_fails_with_a_diagnosis(self):
        # Arrange
        text = json.dumps({"release": {}})

        # Act
        with self.assertRaises(coverage.CoverageError) as raised:
            self.read(text)

        # Assert
        self.assertEqual("Cannot read release.packages of release-policy.json.", str(raised.exception))

    def test_missing_release_policy_names_no_assemblies(self):
        # Arrange
        path = Path(tempfile.gettempdir(), "no-such-release-policy.json")

        # Act
        shipped = coverage.shipped_assemblies(path)

        # Assert
        self.assertEqual([], shipped)


class ConditionValueTests(unittest.TestCase):
    def test_more_covered_than_total_branches_fails(self):
        # Arrange
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        Path(directory.name, "r.cobertura.xml").write_text(report([(1, 1, 2, 1)]), encoding="utf-8")

        # Act
        with self.assertRaises(coverage.CoverageError) as raised:
            coverage.verify(Path(directory.name), policy(), ["Doka.Core"], now=NOW)

        # Assert
        self.assertIn("invalid condition-coverage", str(raised.exception))


class MethodOnlyReportTests(unittest.TestCase):
    def test_report_with_method_lines_only_counts_as_empty(self):
        # Arrange
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        Path(directory.name, "a.cobertura.xml").write_text(report([(1, 1, 0, 0)]), encoding="utf-8")
        method_only = report([(1, 1, 0, 0)]).replace("<lines>", "<methods><method><lines>", 1).replace(
            "</lines>", "</lines></method></methods><lines></lines>", 1)
        Path(directory.name, "b.cobertura.xml").write_text(method_only, encoding="utf-8")

        # Act
        with self.assertRaises(coverage.CoverageError) as raised:
            coverage.verify(Path(directory.name), policy(branch=None), ["Doka.Core"], now=NOW)

        # Assert
        self.assertIn("b.cobertura.xml is an empty or invalid Cobertura report", str(raised.exception))


DATA = Path(__file__).parent / "data"
# The measured reports under data/ were written one to five seconds before this time.
MEASURED_NOW = 1_795_689_210


class MeasuredReportTests(unittest.TestCase):
    def verify(self, name, critical, stored_as="coverage.cobertura.xml"):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        Path(directory.name, stored_as).write_bytes((DATA / name).read_bytes())
        value = {"schemaVersion": 1, "evidenceMaxAgeSeconds": 60,
                 "assemblies": [{"name": "Probe.Lib", "minimumLinePercent": 90, "minimumBranchPercent": 30}],
                 "criticalClasses": [{"assembly": "Probe.Lib", "name": critical, "minimumLinePercent": 100,
                                      "minimumBranchPercent": None}]}
        return coverage.verify(Path(directory.name), value, ["Probe.Lib"], now=MEASURED_NOW)

    def test_coverlet_collector_report_passes(self):
        # Arrange
        name = "coverlet-collector.cobertura.xml"

        # Act
        summary = self.verify(name, "Probe.Lib.Calc/Nested")

        # Assert
        self.assertEqual(["Probe.Lib: lines 10/11 (90.91%), branches 4/8 (50.00%)",
                          "critical class Probe.Lib.Calc/Nested: lines 1/1 (100.00%), branches 0/0 (0.00%)"], summary)

    def test_coverlet_testing_platform_report_passes(self):
        # Arrange
        name = "coverlet-mtp.cobertura.xml"

        # Act
        summary = self.verify(name, "Probe.Lib.Calc/Nested")

        # Assert
        self.assertEqual(["Probe.Lib: lines 10/11 (90.91%), branches 4/8 (50.00%)",
                          "critical class Probe.Lib.Calc/Nested: lines 1/1 (100.00%), branches 0/0 (0.00%)"], summary)

    def test_microsoft_code_coverage_report_passes(self):
        # Arrange
        name = "microsoft-codecoverage.cobertura.xml"

        # Act
        summary = self.verify(name, "Probe.Lib.Calc.Nested")

        # Assert
        self.assertEqual(["Probe.Lib: lines 10/11 (90.91%), branches 2/6 (33.33%)",
                          "critical class Probe.Lib.Calc.Nested: lines 1/1 (100.00%), branches 0/0 (0.00%)"], summary)

    def test_critical_class_of_a_measured_report_includes_its_async_method(self):
        for name, expected in (("coverlet-collector.cobertura.xml", (9, 10, 4, 8)),
                               ("coverlet-mtp.cobertura.xml", (9, 10, 4, 8)),
                               ("microsoft-codecoverage.cobertura.xml", (9, 10, 2, 6))):
            with self.subTest(report=name):
                # Arrange
                directory = tempfile.TemporaryDirectory()
                self.addCleanup(directory.cleanup)
                Path(directory.name, name).write_bytes((DATA / name).read_bytes())
                value = {"schemaVersion": 1, "evidenceMaxAgeSeconds": None,
                         "assemblies": [{"name": "Probe.Lib", "minimumLinePercent": 90, "minimumBranchPercent": 30}],
                         "criticalClasses": [{"assembly": "Probe.Lib", "name": "Probe.Lib.Calc",
                                              "minimumLinePercent": 90, "minimumBranchPercent": 30}]}
                merged = coverage.read_reports(Path(directory.name), value, MEASURED_NOW)

                # Act
                finding = coverage.evaluate(merged, value, ["Probe.Lib"])["findings"][1]

                # Assert
                self.assertEqual(expected, (finding["lines"]["covered"], finding["lines"]["total"],
                                            finding["branches"]["covered"], finding["branches"]["total"]))

    def test_coverlet_nested_class_name_is_unknown_to_microsoft_code_coverage(self):
        # Arrange
        name = "microsoft-codecoverage.cobertura.xml"

        # Act
        with self.assertRaises(coverage.CoverageError) as raised:
            self.verify(name, "Probe.Lib.Calc/Nested")

        # Assert
        self.assertIn("The reports have no class Probe.Lib.Calc/Nested.", str(raised.exception))

    def test_coverlet_testing_platform_file_name_with_timestamp_is_read(self):
        # Arrange
        name = "coverlet-mtp.cobertura.xml"

        # Act
        summary = self.verify(name, "Probe.Lib.Calc/Nested", stored_as="coverage.cobertura.261126103325198.xml")

        # Assert
        self.assertEqual("Probe.Lib: lines 10/11 (90.91%), branches 4/8 (50.00%)", summary[0])

    def test_coverlet_testing_platform_file_name_with_prefix_is_read(self):
        # Arrange
        name = "coverlet-mtp.cobertura.xml"

        # Act
        summary = self.verify(name, "Probe.Lib.Calc/Nested",
                              stored_as="integration-mariadb.coverage.cobertura.261126132205055.xml")

        # Assert
        self.assertEqual("Probe.Lib: lines 10/11 (90.91%), branches 4/8 (50.00%)", summary[0])

    def test_other_file_name_is_not_read(self):
        # Arrange
        name = "coverlet-mtp.cobertura.xml"

        # Act
        with self.assertRaises(coverage.CoverageError) as raised:
            self.verify(name, "Probe.Lib.Calc/Nested", stored_as="coverage.cobertura.backup.xml")

        # Assert
        self.assertIn("No Cobertura reports below", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
