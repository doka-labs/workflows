from tools.coverage import coverage, evidence, patch
from tools.coverage.coverage import Line
from tools.coverage.tests.test_coverage import policy
from tools.coverage.tests.test_evidence import EvidenceTestCase, git

FLOORS = {"minimumLinePercent": 80, "minimumBranchPercent": 50}


class PatchTestCase(EvidenceTestCase):
    def setUp(self):
        super().setUp()
        self.base = git(self.root, "rev-parse", "HEAD").strip()

    def commit(self, message="Change"):
        git(self.root, "add", "--all")
        git(self.root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
            "commit", "--quiet", "-m", message)

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


class AddedLineTests(PatchTestCase):
    def test_lines_added_to_a_file_are_its_new_line_numbers(self):
        # Arrange
        self.write("src/Core/Thing.cs", "class Thing { }\nint a;\nint b;\n")
        self.commit()

        # Act
        added = patch.added_lines(self.root, self.base)

        # Assert
        self.assertEqual({"src/Core/Thing.cs": {2, 3}}, added)

    def test_rewritten_line_counts_as_added(self):
        # Arrange
        self.write("src/Core/Thing.cs", "class Other { }\n")
        self.commit()

        # Act
        added = patch.added_lines(self.root, self.base)

        # Assert
        self.assertEqual({"src/Core/Thing.cs": {1}}, added)

    def test_new_file_has_all_its_lines_added(self):
        # Arrange
        self.write("src/Core/New.cs", "one\ntwo\n")
        self.commit()

        # Act
        added = patch.added_lines(self.root, self.base)

        # Assert
        self.assertEqual({"src/Core/New.cs": {1, 2}}, added)

    def test_deleted_file_has_no_added_lines(self):
        # Arrange
        (self.root / "src" / "Core" / "Thing.cs").unlink()
        self.write("keep.txt", "kept\n")
        self.commit()

        # Act
        added = patch.added_lines(self.root, self.base)

        # Assert
        self.assertEqual({"keep.txt": {1}}, added)

    def test_file_that_only_moved_has_no_added_lines(self):
        # Arrange
        self.write("src/Core/Thing.cs", "".join(f"line {number}\n" for number in range(40)))
        self.commit("Grow")
        base = git(self.root, "rev-parse", "HEAD").strip()
        (self.root / "src" / "Core" / "Thing.cs").rename(self.root / "src" / "Core" / "Moved.cs")
        self.commit("Move")

        # Act
        added = patch.added_lines(self.root, base)

        # Assert
        self.assertEqual({}, added)

    def test_moved_file_with_a_new_line_has_that_line_under_its_new_path(self):
        # Arrange
        text = "".join(f"line {number}\n" for number in range(40))
        self.write("src/Core/Thing.cs", text)
        self.commit("Grow")
        base = git(self.root, "rev-parse", "HEAD").strip()
        (self.root / "src" / "Core" / "Thing.cs").unlink()
        self.write("src/Core/Moved.cs", text + "added\n")
        self.commit("Move and add")

        # Act
        added = patch.added_lines(self.root, base)

        # Assert
        self.assertEqual({"src/Core/Moved.cs": {41}}, added)

    def test_path_with_a_space_and_a_non_ascii_character_is_read_exactly(self):
        # Arrange
        self.write("src/Core/Gr\u00f6\u00dfe und Form.cs", "one\n")
        self.commit()

        # Act
        added = patch.added_lines(self.root, self.base)

        # Assert
        self.assertEqual({"src/Core/Gr\u00f6\u00dfe und Form.cs": {1}}, added)

    def test_path_with_pattern_characters_gets_only_its_own_lines(self):
        # Arrange
        self.write("src/Core/A[b].cs", "one\n")
        self.write("src/Core/Ab.cs", "one\n")
        self.commit("Add both")
        base = git(self.root, "rev-parse", "HEAD").strip()
        self.write("src/Core/A[b].cs", "one\ntwo\n")
        self.write("src/Core/Ab.cs", "one\ntwo\nthree\nfour\n")
        self.commit("Change both")

        # Act
        added = patch.added_lines(self.root, base)

        # Assert
        self.assertEqual({"src/Core/A[b].cs": {2}, "src/Core/Ab.cs": {2, 3, 4}}, added)

    def test_link_that_became_a_regular_file_has_its_lines_added(self):
        # Arrange
        (self.root / "src" / "Core" / "Link.cs").symlink_to("Thing.cs")
        self.commit("Add a link")
        base = git(self.root, "rev-parse", "HEAD").strip()
        (self.root / "src" / "Core" / "Link.cs").unlink()
        self.write("src/Core/Link.cs", "one\ntwo\n")
        self.commit("Replace the link by a file")

        # Act
        added = patch.added_lines(self.root, base)

        # Assert
        self.assertEqual({"src/Core/Link.cs": {1, 2}}, added)

    def test_base_that_is_not_a_commit_id_fails(self):
        # Arrange
        base = "main; rm -rf ."

        # Act
        with self.assertRaises(coverage.CoverageError) as raised:
            patch.added_lines(self.root, base)

        # Assert
        self.assertEqual("The base of the pull request must be a full commit ID.", str(raised.exception))


class MeasureTests(PatchTestCase):
    TRACKED = {"src/Core/Thing.cs": "a" * 40}

    def measure(self, lines, added, floors=FLOORS, tracked=None):
        merged = {"Doka.Core": {(source, "Doka.Core.Thing", number): Line(covered, hit, total)
                                for source, number, covered, hit, total in lines}}
        return patch.measure(merged, policy(patch=floors), added, self.TRACKED if tracked is None else tracked,
                             self.base)

    def test_only_added_instrumented_lines_count(self):
        # Arrange
        lines = [("src/Core/Thing.cs", 1, True, 0, 0), ("src/Core/Thing.cs", 2, True, 1, 2),
                 ("src/Core/Thing.cs", 3, False, 0, 0)]

        # Act
        result = self.measure(lines, {"src/Core/Thing.cs": {2, 3, 4}})

        # Assert
        self.assertEqual(("measured", {"covered": 1, "total": 2}, {"covered": 1, "total": 2}),
                         (result["status"], result["lines"], result["branches"]))

    def test_line_coverage_below_the_patch_floor_is_a_problem(self):
        # Arrange
        lines = [("src/Core/Thing.cs", 2, True, 0, 0), ("src/Core/Thing.cs", 3, False, 0, 0)]

        # Act
        result = self.measure(lines, {"src/Core/Thing.cs": {2, 3}})

        # Assert
        self.assertEqual(["Patch line coverage 50.00% is below 80.00%."], result["problems"])

    def test_branch_coverage_below_the_patch_floor_is_a_problem(self):
        # Arrange
        lines = [("src/Core/Thing.cs", 2, True, 1, 4)]

        # Act
        result = self.measure(lines, {"src/Core/Thing.cs": {2}})

        # Assert
        self.assertEqual(["Patch branch coverage 25.00% is below 50.00%."], result["problems"])

    def test_added_lines_without_branches_do_not_miss_the_branch_floor(self):
        # Arrange
        lines = [("src/Core/Thing.cs", 2, True, 0, 0)]

        # Act
        result = self.measure(lines, {"src/Core/Thing.cs": {2}})

        # Assert
        self.assertEqual([], result["problems"])

    def test_policy_without_a_patch_block_reports_without_a_problem(self):
        # Arrange
        lines = [("src/Core/Thing.cs", 2, False, 0, 0)]

        # Act
        result = self.measure(lines, {"src/Core/Thing.cs": {2}}, floors=None)

        # Assert
        self.assertEqual(([], None, {"covered": 0, "total": 1}),
                         (result["problems"], result["minimumLinePercent"], result["lines"]))

    def test_change_without_an_instrumented_line_is_not_applicable(self):
        # Arrange
        lines = [("src/Core/Thing.cs", 1, False, 0, 0)]

        # Act
        result = self.measure(lines, {"docs/readme.md": {1, 2}})

        # Assert
        self.assertEqual(("not-applicable", [], "patch: no instrumented line was added"),
                         (result["status"], result["problems"], patch.summary(result)))

    def test_measured_source_outside_the_commit_makes_the_value_partial_and_unenforced(self):
        # Arrange
        lines = [("src/Core/Thing.cs", 2, False, 0, 0), ("/home/runner/gen/Thing.g.cs", 1, True, 0, 0)]

        # Act
        result = self.measure(lines, {"src/Core/Thing.cs": {2}})

        # Assert
        self.assertEqual(("partial", []), (result["status"], result["problems"]))

    def test_summary_names_the_counters(self):
        # Arrange
        lines = [("src/Core/Thing.cs", 2, True, 1, 2), ("src/Core/Thing.cs", 3, True, 0, 0)]

        # Act
        text = patch.summary(self.measure(lines, {"src/Core/Thing.cs": {2, 3}}))

        # Assert
        self.assertEqual("patch: lines 2/2 (100.00%), branches 1/2 (50.00%)", text)


class PatchEvidenceTests(PatchTestCase):
    def document(self, problems=False):
        self.write("src/Core/Thing.cs", "class Thing { }\nint a;\n")
        self.commit()
        value = policy(line=50, branch=50, patch={"minimumLinePercent": 100 if problems else 50,
                                                 "minimumBranchPercent": 50})
        base = super().document(value=value, context="pull-request")
        merged = {"Doka.Core": {("src/Core/Thing.cs", "Doka.Core.Thing", 1): Line(True, 1, 2),
                                ("src/Core/Thing.cs", "Doka.Core.Thing", 2): Line(False, 0, 0)}}
        changed = patch.measure(merged, value, patch.added_lines(self.root, self.base),
                                evidence.tracked_files(self.root), self.base)
        base["patch"] = changed
        base["evaluation"]["status"] = "failed" if changed["problems"] else "passed"
        return base

    def test_pull_request_evidence_carries_its_patch_measurement(self):
        # Arrange
        document = self.document()

        # Act
        parsed = evidence.parse(evidence.serialize(document))

        # Assert
        self.assertEqual(("measured", {"covered": 0, "total": 1}), (parsed["patch"]["status"],
                                                                   parsed["patch"]["lines"]))

    def test_missed_patch_floor_fails_the_evidence(self):
        # Arrange
        document = self.document(problems=True)

        # Act
        parsed = evidence.parse(evidence.serialize(document))

        # Assert
        self.assertEqual(("failed", ["Patch line coverage 0.00% is below 100.00%."]),
                         (parsed["evaluation"]["status"], parsed["patch"]["problems"]))

    def test_passed_status_beside_a_missed_patch_floor_fails(self):
        # Arrange
        document = self.document(problems=True)
        document["evaluation"]["status"] = "passed"

        # Act
        with self.assertRaises(coverage.CoverageError) as raised:
            evidence.parse(evidence.serialize(document))

        # Assert
        self.assertIn("evaluation.status differs from its findings.", str(raised.exception))

    def test_patch_measurement_outside_a_pull_request_fails(self):
        # Arrange
        document = self.document()
        document["identity"]["context"] = "branch"

        # Act
        with self.assertRaises(coverage.CoverageError) as raised:
            evidence.parse(evidence.serialize(document))

        # Assert
        self.assertIn("Only the measurement of a pull request has a patch measurement.", str(raised.exception))

    def test_patch_totals_that_differ_from_the_files_fail(self):
        # Arrange
        document = self.document()
        document["patch"]["lines"] = {"covered": 1, "total": 1}

        # Act
        with self.assertRaises(coverage.CoverageError) as raised:
            evidence.parse(evidence.serialize(document))

        # Assert
        self.assertIn("The patch totals differ from the patch files.", str(raised.exception))
