import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.release_lines import attestation, qualification
from tools.release_lines.__main__ import main
from tools.release_lines.github import GitHubError

NAMESPACE = "http://microsoft.com/schemas/VisualStudio/TeamTest/2010"
TREE = "c" * 40
HISTORY = {"a" * 40: (0, TREE), "b" * 40: (1, "d" * 40)}
CI = ".github/workflows/ci.yml"
OTHER = ".github/workflows/other.yml"
PROJECTS = {"Doka.Example.Tests": "tests/Doka.Example.Tests/Doka.Example.Tests.csproj",
            "Doka.Example.FunctionalTests": "tests/Doka.Example.FunctionalTests/Doka.Example.FunctionalTests.csproj"}


DATA = Path(__file__).parent / "data"
# The adapter and the skip reason element each runner writes, as in the measured files under data/.
RUNNERS = {
    "vstest": ("executor://xunit/VsTestRunner3/netcore/",
               "<Output><ErrorInfo><Message>{}</Message></ErrorInfo></Output>"),
    "mtp": ("executor://42966c0f-b13d-4371-92ed-76191e4e732e/xunit.v3/4.0.3", "<Output><StdOut>{}</StdOut></Output>"),
}


def trx(results, outcome=None, counters=None, runner="vstest", adapter=None, reason_layout=None):
    definitions, entries = [], []
    runner_adapter, runner_layout = RUNNERS[runner]
    for index, (assembly, outcome, reason) in enumerate(results):
        test_id = f"00000000-0000-0000-0000-{index:012d}"
        definitions.append(f'<UnitTest name="T{index}" id="{test_id}"><TestMethod '
                           f'codeBase="/w/artifacts/bin/{assembly}/release/{assembly}.dll" className="C" '
                           f'name="T{index}" adapterTypeName="{adapter or runner_adapter}" /></UnitTest>')
        output = (reason_layout or runner_layout).format(reason) if reason is not None else ""
        entries.append(f'<UnitTestResult testId="{test_id}" testName="T{index}" outcome="{outcome}">{output}'
                       "</UnitTestResult>")

    failed = sum(item[1] == "Failed" for item in results)
    values = {"total": len(results), "failed": failed, "error": 0, "timeout": 0, "aborted": 0, **(counters or {})}
    summary = (f'<ResultSummary outcome="{outcome or ("Failed" if failed else "Completed")}"><Counters '
               + " ".join(f'{name}="{value}"' for name, value in values.items()) + " /></ResultSummary>")
    return (f'<?xml version="1.0" encoding="utf-8"?><TestRun xmlns="{NAMESPACE}"><Results>{"".join(entries)}'
            f'</Results><TestDefinitions>{"".join(definitions)}</TestDefinitions>{summary}</TestRun>')


class TestResultTests(unittest.TestCase):
    runner = "vstest"
    summary = {}

    def check(self, files, skips=frozenset()):
        with tempfile.TemporaryDirectory() as directory:
            paths = []
            for name, results in files.items():
                path = Path(directory) / name
                path.write_text(trx(results, runner=self.runner, **self.summary), encoding="utf-8")
                paths.append(path)

            return qualification.check_tests(paths, PROJECTS, set(skips))

    def failure(self, files, skips=frozenset()):
        with self.assertRaises(qualification.QualificationError) as raised:
            self.check(files, skips)

        return str(raised.exception)

    def test_complete_passing_results_pass(self):
        # Arrange
        files = {"unit.trx": [("Doka.Example.Tests", "Passed", None)] * 2,
                 "functional.trx": [("Doka.Example.FunctionalTests", "Passed", None)]}

        # Act
        summary = self.check(files)

        # Assert
        self.assertEqual([("Doka.Example.FunctionalTests", 1, 0), ("Doka.Example.Tests", 2, 0)],
                         [(item["assembly"], item["passed"], item["skipped"]) for item in summary])

    def test_failed_test_fails(self):
        # Arrange
        files = {"unit.trx": [("Doka.Example.Tests", "Failed", None), ("Doka.Example.FunctionalTests", "Passed", None)]}

        # Act
        message = self.failure(files)

        # Assert
        self.assertIn("reports a failed, errored, timed out or aborted run", message)

    def test_failed_result_under_a_clean_summary_fails(self):
        # Arrange
        files = {"unit.trx": [("Doka.Example.Tests", "Failed", None), ("Doka.Example.FunctionalTests", "Passed", None)]}
        self.summary = {"outcome": "Completed", "counters": {"failed": 0}}

        # Act
        message = self.failure(files)

        # Assert
        self.assertIn("ended with Failed", message)

    def test_aborted_run_with_passing_results_fails(self):
        # Arrange
        files = {"unit.trx": [("Doka.Example.Tests", "Passed", None), ("Doka.Example.FunctionalTests", "Passed", None)]}
        self.summary = {"outcome": "Aborted", "counters": {"error": 1}}

        # Act
        message = self.failure(files)

        # Assert
        self.assertIn("reports a failed, errored, timed out or aborted run", message)

    def test_summary_with_another_total_fails(self):
        # Arrange
        files = {"unit.trx": [("Doka.Example.Tests", "Passed", None), ("Doka.Example.FunctionalTests", "Passed", None)]}
        self.summary = {"outcome": None, "counters": {"total": 3}}

        # Act
        message = self.failure(files)

        # Assert
        self.assertIn("summarizes another number of results", message)

    def test_project_without_results_fails(self):
        # Arrange
        files = {"unit.trx": [("Doka.Example.Tests", "Passed", None)]}

        # Act
        message = self.failure(files)

        # Assert
        self.assertIn("without results: Doka.Example.FunctionalTests", message)

    def test_results_of_unknown_assembly_fail(self):
        # Arrange
        files = {"unit.trx": [("Doka.Example.Tests", "Passed", None), ("Doka.Example.FunctionalTests", "Passed", None),
                              ("Doka.Other.Tests", "Passed", None)]}

        # Act
        message = self.failure(files)

        # Assert
        self.assertIn("Doka.Other.Tests, which is not a test project", message)

    def test_same_result_file_twice_fails(self):
        # Arrange
        results = [("Doka.Example.Tests", "Passed", None), ("Doka.Example.FunctionalTests", "Passed", None)]
        files = {"a.trx": results, "b.trx": results}

        # Act
        message = self.failure(files)

        # Assert
        self.assertIn("a.trx and", message)
        self.assertIn("b.trx are the same result file", message)

    def test_same_tests_in_the_runs_of_two_engines_are_counted_in_both(self):
        # Arrange
        first = [("Doka.Example.Tests", "Passed", None), ("Doka.Example.FunctionalTests", "Passed", None)]
        second = [("Doka.Example.Tests", "Passed", None),
                  ("Doka.Example.FunctionalTests", "NotExecuted", "not on this engine")]
        files = {"engine-a.trx": first, "engine-b.trx": second}

        # Act
        summary = self.check(files, {"Doka.Example.FunctionalTests"})

        # Assert
        self.assertEqual([(1, 1, 2), (2, 0, 2)],
                         [(item["passed"], item["skipped"], len(item["trx"])) for item in summary])

    def test_each_result_file_records_its_run_and_its_own_counts(self):
        # Arrange
        first = [("Doka.Example.Tests", "Passed", None), ("Doka.Example.FunctionalTests", "Passed", None)]
        second = [("Doka.Example.Tests", "Passed", None),
                  ("Doka.Example.FunctionalTests", "NotExecuted", "not on this engine")]
        with tempfile.TemporaryDirectory() as directory:
            paths = []
            for run, results in (("results-engine-a", first), ("results-engine-b", second)):
                path = Path(directory) / run / "integration.trx"
                path.parent.mkdir()
                path.write_text(trx(results, runner=self.runner), encoding="utf-8")
                paths.append(path)

            # Act
            summary = qualification.check_tests(paths, PROJECTS, {"Doka.Example.FunctionalTests"},
                                                root=Path(directory))

        # Assert
        functional = next(item for item in summary if item["assembly"] == "Doka.Example.FunctionalTests")
        self.assertEqual([("integration.trx", "results-engine-a", 1, 0), ("integration.trx", "results-engine-b", 0, 1)],
                         [(entry["file"], entry["run"], entry["passed"], entry["skipped"])
                          for entry in functional["trx"]])

    def test_run_is_the_artifact_directory_also_for_a_file_in_a_directory_of_the_archive(self):
        # Arrange
        results = [("Doka.Example.Tests", "Passed", None), ("Doka.Example.FunctionalTests", "Passed", None)]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "results-engine-a" / "reports" / "integration.trx"
            path.parent.mkdir(parents=True)
            path.write_text(trx(results, runner=self.runner), encoding="utf-8")

            # Act
            summary = qualification.check_tests([path], PROJECTS, set(), root=Path(directory))

        # Assert
        self.assertEqual({"results-engine-a"}, {entry["run"] for item in summary for entry in item["trx"]})

    def test_file_directly_in_the_result_directory_belongs_to_the_run_of_that_directory(self):
        # Arrange
        results = [("Doka.Example.Tests", "Passed", None), ("Doka.Example.FunctionalTests", "Passed", None)]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "test-results"
            root.mkdir()
            path = root / "unit.trx"
            path.write_text(trx(results, runner=self.runner), encoding="utf-8")

            # Act
            summary = qualification.check_tests([path], PROJECTS, set(), root=root)

        # Assert
        self.assertEqual({"test-results"}, {entry["run"] for item in summary for entry in item["trx"]})

    def test_skip_with_reason_in_named_project_passes(self):
        # Arrange
        files = {"unit.trx": [("Doka.Example.Tests", "Passed", None),
                              ("Doka.Example.FunctionalTests", "NotExecuted", "[spec-engine-limit:X] reason")]}

        # Act
        summary = self.check(files, {"Doka.Example.FunctionalTests"})

        # Assert
        self.assertEqual(1, summary[0]["skipped"])

    def test_skip_outside_named_projects_fails(self):
        # Arrange
        files = {"unit.trx": [("Doka.Example.Tests", "NotExecuted", "reason"),
                              ("Doka.Example.FunctionalTests", "Passed", None)]}

        # Act
        message = self.failure(files, {"Doka.Example.FunctionalTests"})

        # Assert
        self.assertIn("accepts no skips there", message)

    def test_skip_without_reason_fails(self):
        # Arrange
        files = {"unit.trx": [("Doka.Example.Tests", "Passed", None),
                              ("Doka.Example.FunctionalTests", "NotExecuted", "  ")]}

        # Act
        message = self.failure(files, {"Doka.Example.FunctionalTests"})

        # Assert
        self.assertIn("without a reason", message)

    def test_trx_digests_are_recorded(self):
        # Arrange
        files = {"unit.trx": [("Doka.Example.Tests", "Passed", None), ("Doka.Example.FunctionalTests", "Passed", None)]}

        # Act
        summary = self.check(files)

        # Assert
        self.assertEqual(64, len(summary[0]["trx"][0]["sha256"]))

    def test_no_results_fail(self):
        # Arrange
        files = {}

        # Act
        message = self.failure(files)

        # Assert
        self.assertIn("No TRX", message)

    def test_skip_reason_in_the_other_runners_element_fails(self):
        # Arrange
        other = "mtp" if self.runner == "vstest" else "vstest"
        self.summary = {"reason_layout": RUNNERS[other][1]}
        files = {"unit.trx": [("Doka.Example.Tests", "Passed", None),
                              ("Doka.Example.FunctionalTests", "NotExecuted", "reason")]}

        # Act
        message = self.failure(files, {"Doka.Example.FunctionalTests"})

        # Assert
        self.assertIn("without a reason", message)

    def test_unknown_test_adapter_fails(self):
        # Arrange
        self.summary = {"adapter": "executor://xunit/VsTestRunner2/netcoreapp/"}
        files = {"unit.trx": [("Doka.Example.Tests", "Passed", None), ("Doka.Example.FunctionalTests", "Passed", None)]}

        # Act
        message = self.failure(files)

        # Assert
        self.assertIn("executor://xunit/VsTestRunner2/netcoreapp/, whose TRX layout is not known", message)


class TestingPlatformResultTests(TestResultTests):
    runner = "mtp"


class MeasuredTrxTests(unittest.TestCase):
    def read(self, name):
        return {(result["outcome"], result["reason"]) for result in qualification.read_trx(DATA / name)}

    def test_vstest_file_yields_every_skip_reason(self):
        # Arrange
        name = "xunit-v3-vstest.trx"

        # Act
        results = self.read(name)

        # Assert
        self.assertEqual({("Passed", ""), ("NotExecuted", "static reason"), ("NotExecuted", "dynamic reason"),
                          ("NotExecuted", "conditional reason")}, results)

    def test_testing_platform_file_yields_every_skip_reason(self):
        # Arrange
        name = "xunit-v3-mtp.trx"

        # Act
        results = self.read(name)

        # Assert
        self.assertEqual({("Passed", ""), ("NotExecuted", "static reason"), ("NotExecuted", "dynamic reason"),
                          ("NotExecuted", "conditional reason")}, results)

    def test_xunit_v2_vstest_file_yields_its_skip_reason(self):
        # Arrange
        name = "xunit-v2-vstest.trx"

        # Act
        results = self.read(name)

        # Assert
        self.assertEqual({("Passed", ""), ("NotExecuted", "static reason")}, results)

    def test_theory_with_one_test_id_for_all_its_results_is_counted_per_result(self):
        # Arrange
        assembly = "Doka.EntityFrameworkCore.MySql.Tests"
        projects = {assembly: f"tests/{assembly}/{assembly}.csproj"}
        results = qualification.read_trx(DATA / "xunit-v2-vstest-theory.trx")

        # Act
        summary = qualification.check_tests([DATA / "xunit-v2-vstest-theory.trx"], projects, set())

        # Assert
        self.assertEqual(1, len({result["testId"] for result in results}))
        self.assertEqual([(assembly, 2, 0)], [(item["assembly"], item["passed"], item["skipped"]) for item in summary])


class RestoreQualificationTests(unittest.TestCase):
    def test_restore_uses_the_same_project_inventory_as_qualification(self):
        # Arrange
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "src" / "Test Project.csproj"
            fixture = project.parent / ".fixtures" / "Fixture.csproj"
            fixture.parent.mkdir(parents=True)
            project.touch()
            fixture.touch()

            # Act
            with patch.object(qualification.subprocess, "run") as restore:
                restore.return_value.returncode = 0
                result = main(["restore-qualification", "--root", str(root)])

            # Assert
            self.assertEqual(0, result)
            restore.assert_called_once_with(
                ["dotnet", "restore", str(project), "--locked-mode", "-p:NuGetAudit=false"],
                cwd=root, check=False)


class PackageValidationTests(unittest.TestCase):
    """The qualification validates the exact archives; the SDK, MSBuild and the tool are replaced by fakes here."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.packages = self.root / "packages"
        self.packages.mkdir()
        self.calls = []
        self.tool_code = 0

    def run_fake(self, command, **options):
        from types import SimpleNamespace

        self.calls.append(command)
        if command[:2] == ["dotnet", "--version"]:
            return SimpleNamespace(returncode=0, stdout="10.0.404\n")

        if command[:3] == ["dotnet", "tool", "install"]:
            tool = Path(command[command.index("--tool-path") + 1]) / "apicompat"
            tool.parent.mkdir(parents=True, exist_ok=True)
            tool.touch()
            return SimpleNamespace(returncode=0, stdout="")

        if command[:2] == ["dotnet", "msbuild"]:
            import json

            return SimpleNamespace(returncode=0, stdout=json.dumps({
                "Properties": {"TargetFramework": "net10.0", "RunPackageValidationWithoutReferences": "true"},
                "Items": {}}))

        if command[0].endswith("apicompat"):
            return SimpleNamespace(returncode=self.tool_code, stdout="")

        return SimpleNamespace(returncode=0, stdout="")

    def fetch_fake(self, url, headers, timeout):
        import json

        if url.endswith("index.json"):
            return 200, json.dumps({"resources": [{"@type": "PackageBaseAddress/3.0.0",
                                                   "@id": "https://api.nuget.org/v3-flatcontainer/"}]}).encode()

        return 200, b"tool package"

    def check(self, evaluated, ids, archives=None):
        (self.root / "global.json").write_text("{}", encoding="ascii")
        for name in ids if archives is None else archives:
            (self.packages / f"{name}.1.2.3.nupkg").write_bytes(name.encode())
        projects = [self.root / "src" / name / f"{name}.csproj" for name in evaluated]
        with patch.object(qualification, "source_projects", lambda root: projects), \
                patch.object(qualification, "evaluate", lambda root, project, names, settings: evaluated[project.stem]):
            return qualification.require_package_validation(
                self.root, ids, package_dir=self.packages, version="1.2.3", configuration="Release",
                work=self.root / "work", run=self.run_fake, fetcher=self.fetch_fake,
                verifier=lambda path, timeout: None)

    def test_validated_archive_is_recorded_with_its_digest(self):
        # Arrange
        evaluated = {"Core": {"PackageId": "Doka.Core", "IsPackable": "true", "EnablePackageValidation": "true"},
                     "Tests": {"PackageId": "Tests", "IsPackable": "false", "EnablePackageValidation": ""}}

        # Act
        result = self.check(evaluated, ["Doka.Core"])

        # Assert
        import hashlib

        self.assertEqual([{"package": "Doka.Core", "project": "src/Core/Core.csproj", "configuration": "Release",
                           "nupkg": "Doka.Core.1.2.3.nupkg", "sha256": hashlib.sha256(b"Doka.Core").hexdigest(),
                           "baselineVersion": None}], result)
        build = next(call for call in self.calls if call[:2] == ["dotnet", "build"])
        self.assertIn("-property:Configuration=Release", build)
        self.assertIn("-property:PackageVersion=1.2.3", build)
        tool = next(call for call in self.calls if call[0].endswith("apicompat"))
        self.assertEqual(["package", str(self.packages / "Doka.Core.1.2.3.nupkg")], tool[1:3])

    def test_build_uses_a_locked_restore_with_its_own_properties(self):
        # Arrange
        evaluated = {"Core": {"PackageId": "Doka.Core", "IsPackable": "true", "EnablePackageValidation": "true"}}

        # Act
        self.check(evaluated, ["Doka.Core"])

        # Assert
        dotnet = [call for call in self.calls if call[:2] in (["dotnet", "restore"], ["dotnet", "build"])]
        restore, build = dotnet
        self.assertEqual((["dotnet", "restore"], ["dotnet", "build"]), (restore[:2], build[:2]))
        self.assertIn("--locked-mode", restore)
        properties = [argument for argument in build if argument.startswith("-property:")]
        self.assertEqual(properties, [argument for argument in restore if argument.startswith("-property:")])

    def test_failing_restore_stops_before_the_build(self):
        # Arrange
        evaluated = {"Core": {"PackageId": "Doka.Core", "IsPackable": "true", "EnablePackageValidation": "true"}}
        original = self.run_fake

        def failing_restore(command, **options):
            from types import SimpleNamespace

            if command[:2] == ["dotnet", "restore"]:
                self.calls.append(command)
                return SimpleNamespace(returncode=1, stdout="")

            return original(command, **options)

        self.run_fake = failing_restore

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            self.check(evaluated, ["Doka.Core"])

        # Assert
        self.assertIn("Cannot restore src/Core/Core.csproj in Release in locked mode", str(raised.exception))
        self.assertFalse(any(call[:2] == ["dotnet", "build"] for call in self.calls))

    def test_package_without_validation_in_the_pack_configuration_fails(self):
        # Arrange
        evaluated = {"Core": {"PackageId": "Doka.Core", "IsPackable": "true", "EnablePackageValidation": "false"}}

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            self.check(evaluated, ["Doka.Core"])

        # Assert
        self.assertIn("without EnablePackageValidation in Release", str(raised.exception))

    def test_missing_package_fails(self):
        # Arrange
        evaluated = {"Core": {"PackageId": "Doka.Core", "IsPackable": "true", "EnablePackageValidation": "true"}}

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            self.check(evaluated, ["Doka.Core", "Doka.Other"])

        # Assert
        self.assertIn("Doka.Other", str(raised.exception))

    def test_artifact_with_another_archive_fails(self):
        # Arrange
        evaluated = {"Core": {"PackageId": "Doka.Core", "IsPackable": "true", "EnablePackageValidation": "true"}}

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            self.check(evaluated, ["Doka.Core"], archives=["Doka.Core", "Doka.Extra"])

        # Assert
        self.assertIn("exactly the release packages", str(raised.exception))

    def test_archive_the_tool_rejects_fails(self):
        # Arrange
        evaluated = {"Core": {"PackageId": "Doka.Core", "IsPackable": "true", "EnablePackageValidation": "true"}}
        self.tool_code = 1

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            self.check(evaluated, ["Doka.Core"])

        # Assert
        self.assertIn("Package validation of Doka.Core.1.2.3.nupkg failed", str(raised.exception))

    def test_configuration_that_is_not_a_name_fails(self):
        # Arrange
        configuration = "Release;Foo=1"

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            qualification.require_package_validation(self.root, ["Doka.Core"], package_dir=self.packages,
                                                     version="1.2.3", configuration=configuration, work=self.root)

        # Assert
        self.assertIn("MSBuild configuration name", str(raised.exception))


class GateJobTests(unittest.TestCase):
    def test_gate_with_successful_matrix_rows_passes(self):
        # Arrange
        jobs = [{"name": "ci / tests (mysql)", "status": "completed", "conclusion": "success"},
                {"name": "ci / tests (mariadb)", "status": "completed", "conclusion": "success"}]

        # Act
        gates = qualification.require_gate_jobs(jobs, ["ci / tests"])

        # Assert
        self.assertEqual(["ci / tests (mariadb)", "ci / tests (mysql)"], gates[0]["jobs"])

    def test_skipped_gate_fails(self):
        # Arrange
        jobs = [{"name": "repository-qualification", "status": "completed", "conclusion": "skipped"}]

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            qualification.require_gate_jobs(jobs, ["repository-qualification"])

        # Assert
        self.assertIn("missing, skipped or unsuccessful", str(raised.exception))

    def test_missing_gate_fails(self):
        # Arrange
        jobs = [{"name": "other", "status": "completed", "conclusion": "success"}]

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            qualification.require_gate_jobs(jobs, ["repository-qualification"])

        # Assert
        self.assertIn("'repository-qualification'", str(raised.exception))


class LegacyAttestations:
    """Model the GitHub listing of a repository that has only v1 qualifications."""

    def request(self, route):
        return {"attestations": [{}] if route.endswith("pr-qualification-v1.md") else []}


class PrQualificationTests(unittest.TestCase):
    def verify(self, predicates):
        def fake(subject, repository, predicate_type):
            self.assertEqual(attestation.PR_QUALIFICATION, predicate_type)
            return [{"predicate": {"schemaVersion": 1, "scope": "full", "baseSha": "b" * 40,
                                   "baseTree": "d" * 40, **predicate}, "runId": run, "attempt": attempt}
                    for predicate, run, attempt in predicates]

        return fake

    def test_latest_attempt_of_the_matching_run_is_selected(self):
        # Arrange
        base = {"tree": TREE, "repository": "doka-labs/Example", "baseRef": "refs/heads/main", "workflow": CI}
        fake = self.verify([(base, 12, 2), (base, 12, 1), ({**base, "baseRef": "refs/heads/x"}, 99, 1),
                            ({**base, "workflow": OTHER}, 98, 1)])

        # Act
        selected = qualification.verify_pr_qualification(Path(__file__), "doka-labs/Example", "a" * 40,
                                                         "refs/heads/main", CI, history=HISTORY, names=[],
                                                         api=LegacyAttestations(), verify=fake)

        # Assert
        self.assertEqual((12, 2), (selected["runId"], selected["attempt"]))

    def test_attestation_of_other_line_fails(self):
        # Arrange
        fake = self.verify([({"tree": TREE, "repository": "doka-labs/Example", "baseRef": "refs/heads/x",
                              "workflow": CI}, 1, 1)])

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            qualification.verify_pr_qualification(Path(__file__), "doka-labs/Example", "a" * 40, "refs/heads/main", CI,
                                                  history=HISTORY, names=[], api=LegacyAttestations(), verify=fake)

        # Assert
        self.assertIn("No pull request into refs/heads/main", str(raised.exception))

    def test_attestation_of_other_workflow_fails(self):
        # Arrange
        fake = self.verify([({"tree": TREE, "repository": "doka-labs/Example", "baseRef": "refs/heads/main",
                              "workflow": OTHER}, 1, 1)])

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            qualification.verify_pr_qualification(Path(__file__), "doka-labs/Example", "a" * 40, "refs/heads/main", CI,
                                                  history=HISTORY, names=[], api=LegacyAttestations(), verify=fake)

        # Assert
        self.assertIn(f"with {CI}", str(raised.exception))


class AttestationTests(unittest.TestCase):
    def test_tree_subject_holds_only_the_tree(self):
        # Arrange
        with tempfile.TemporaryDirectory() as directory:
            # Act
            path = attestation.tree_subject(Path(directory), TREE)
            content = path.read_text(encoding="ascii")

        # Assert
        self.assertEqual((f"git-tree-{TREE}.txt", f"{TREE}\n"), (path.name, content))

    def test_invalid_tree_fails(self):
        # Arrange
        with tempfile.TemporaryDirectory() as directory:
            # Act
            with self.assertRaises(GitHubError) as raised:
                attestation.tree_subject(Path(directory), "abc")

        # Assert
        self.assertIn("40 lowercase", str(raised.exception))

    def test_verify_reads_predicate_and_run_identity(self):
        # Arrange
        output = ('[{"verificationResult": {"statement": {"predicateType": "%s", "predicate": {"tree": "t"}, '
                  '"subject": [{"name": "git-tree-t.txt", "digest": {"sha256": "ab"}}]}, '
                  '"signature": {"certificate": {"runInvocationURI": '
                  '"https://github.com/doka-labs/Example/actions/runs/42/attempts/3", "sourceRepositoryDigest": "d", '
                  '"sourceRepositoryRef": "refs/pull/1/merge"}}}}]' % attestation.PR_QUALIFICATION)

        def run(command, **kwargs):
            self.assertIn("--signer-workflow", command)
            self.assertEqual(attestation.SIGNERS[attestation.PR_QUALIFICATION],
                             command[command.index("--signer-workflow") + 1])
            self.assertEqual("1000", command[command.index("--limit") + 1])
            return type("Completed", (), {"returncode": 0, "stdout": output})()

        # Act
        result = attestation.verify(Path("s"), "doka-labs/Example", attestation.PR_QUALIFICATION, run=run)

        # Assert
        self.assertEqual([(42, 3, {"tree": "t"}, {"git-tree-t.txt": "ab"})],
                         [(item["runId"], item["attempt"], item["predicate"], item["subjects"]) for item in result])

    def test_attestation_of_other_repository_fails(self):
        # Arrange
        output = ('[{"verificationResult": {"statement": {"predicateType": "%s", "predicate": {}}, '
                  '"signature": {"certificate": {"runInvocationURI": '
                  '"https://github.com/other/Repo/actions/runs/42/attempts/1"}}}}]' % attestation.PR_QUALIFICATION)

        def run(command, **kwargs):
            return type("Completed", (), {"returncode": 0, "stdout": output})()

        # Act
        with self.assertRaises(GitHubError) as raised:
            attestation.verify(Path("s"), "doka-labs/Example", attestation.PR_QUALIFICATION, run=run)

        # Assert
        self.assertIn("run identity", str(raised.exception))


class GateBindingTests(unittest.TestCase):
    RELEASE = ".github/workflows/release.yml"

    def qualify(self, gates, attested):
        from unittest import mock

        from tools.release_lines import coordinator

        policy = {"repository": "doka-labs/Example", "release": {"packages": []},
                  "qualification": {"gates": gates, "testResults": {"skips": []}}}
        environment = {"GITHUB_REPOSITORY": "doka-labs/Example", "GITHUB_REF": "refs/heads/main",
                       "GITHUB_SHA": "a" * 40, "GITHUB_RUN_ID": "5", "GITHUB_RUN_ATTEMPT": "1",
                       "GITHUB_WORKFLOW_REF": f"doka-labs/Example/{self.RELEASE}@refs/heads/main"}

        def verify(subject, repository, predicate_type):
            return [{"predicate": {"tree": TREE, "repository": "doka-labs/Example", "baseRef": "refs/heads/main",
                                   "workflow": workflow, "scope": "full", "schemaVersion": 1,
                                   "baseSha": "b" * 40, "baseTree": "d" * 40,
                                   "gates": [{"name": name, "conclusion": "success"}
                                                                   for name in names]},
                     "runId": index + 1, "attempt": 1} for index, (workflow, names) in enumerate(attested)]

        authority = {"policy": policy, "commit": "b" * 40}
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(qualification, "git_tree", return_value=TREE), \
                mock.patch.object(qualification, "first_parent_history", return_value=HISTORY), \
                mock.patch.object(coordinator, "observe_authority", return_value=authority), \
                mock.patch.object(qualification.policies, "freeze_line", return_value={}), \
                mock.patch.object(qualification, "run_jobs", return_value=[
                    {"name": "release / Build", "status": "completed", "conclusion": "success"}]), \
                mock.patch.object(qualification, "check_tests", return_value=[]), \
                mock.patch.object(qualification, "test_projects", return_value={}), \
                mock.patch.object(qualification, "require_package_validation", return_value=[]):
            return qualification.qualify(LegacyAttestations(), environment, Path(directory), version="1.2.3",
                                         qualification_only=False,
                                         trx_dir=Path(directory), output=Path(directory), package_dir=Path(directory),
                                         verify=verify)

    def test_each_gate_counts_in_the_attestation_of_its_workflow(self):
        # Arrange
        gates = [{"name": "ci / Build", "kind": "protected-check", "workflow": CI},
                 {"name": "other / Check", "kind": "protected-check", "workflow": OTHER}]

        # Act
        result = self.qualify(gates, [(CI, ["ci / Build"]), (OTHER, ["other / Check"])])

        # Assert
        self.assertEqual(2, result["gates"])

    def test_gate_attested_by_another_workflow_fails(self):
        # Arrange
        gates = [{"name": "ci / Build", "kind": "protected-check", "workflow": CI}]

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            self.qualify(gates, [(OTHER, ["ci / Build"])])

        # Assert
        self.assertIn(f"with {CI}", str(raised.exception))

    def test_candidate_gate_of_another_workflow_fails(self):
        # Arrange
        gates = [{"name": "release / Build", "kind": "candidate-produced", "workflow": OTHER}]

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            self.qualify(gates, [])

        # Assert
        self.assertIn("belong to another workflow", str(raised.exception))

    def test_candidate_gate_of_this_workflow_passes(self):
        # Arrange
        gates = [{"name": "release / Build", "kind": "candidate-produced", "workflow": self.RELEASE}]

        # Act
        result = self.qualify(gates, [])

        # Assert
        self.assertEqual(1, result["gates"])


class DocumentationChainTests(unittest.TestCase):
    TREES = {"t3": "c" * 40, "t2": "b" * 40, "t1": "a" * 40}

    def chain(self, predicates, classified):
        from unittest import mock

        runs = {self.TREES["t1"]: 1, self.TREES["t2"]: 2, self.TREES["t3"]: 3}
        history = {str(run) * 40: (3 - run, tree) for tree, run in runs.items()}
        history["0" * 40] = (3, "d" * 40)

        def verify(subject, repository, predicate_type):
            tree = subject.read_text(encoding="ascii").strip()
            base = str(runs[tree] - 1) * 40
            return [{"predicate": {"tree": tree, "repository": "doka-labs/Example", "baseRef": "refs/heads/main",
                                   "baseSha": base, "baseTree": history[base][1],
                                   "workflow": CI, "schemaVersion": 1, **predicates[tree]},
                     "runId": runs[tree], "attempt": 1}]

        with mock.patch.object(qualification.change_scope, "classify",
                               side_effect=lambda root, base, head: classified[(base, head)]):
            return qualification.qualification_chain(Path("."), "doka-labs/Example", "3" * 40, "refs/heads/main",
                                                     CI, [], history=history, api=LegacyAttestations(), verify=verify)

    def test_documentation_steps_lead_to_the_full_qualification(self):
        # Arrange
        t1, t2, t3 = self.TREES["t1"], self.TREES["t2"], self.TREES["t3"]
        predicates = {t3: {"scope": "docs", "baseTree": t2}, t2: {"scope": "docs", "baseTree": t1},
                      t1: {"scope": "full"}}
        docs = {"scope": "docs", "nonDocumentation": []}

        # Act
        pr, chain = self.chain(predicates, {(t2, t3): docs, (t1, t2): docs})

        # Assert
        self.assertEqual(t1, pr["predicate"]["tree"])
        self.assertEqual([{"tree": t3, "scope": "docs"}, {"tree": t2, "scope": "docs"}], chain)

    def test_recomputed_code_change_fails(self):
        # Arrange
        t2, t3 = self.TREES["t2"], self.TREES["t3"]
        predicates = {t3: {"scope": "docs", "baseTree": t2}, t2: {"scope": "full"}}
        code = {"scope": "full", "nonDocumentation": ["src/Code.cs"]}

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            self.chain(predicates, {(t2, t3): code})

        # Assert
        self.assertIn("attested as docs but classified as full: src/Code.cs", str(raised.exception))

    def test_qualification_without_scope_fails(self):
        # Arrange
        predicates = {self.TREES["t3"]: {}}

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            self.chain(predicates, {})

        # Assert
        self.assertIn("has no valid scope", str(raised.exception))


class PrPredicateScopeTests(unittest.TestCase):
    def test_predicate_records_the_scope_and_base_tree(self):
        # Arrange
        import os
        import subprocess
        from unittest import mock

        environment = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)

        def git(*arguments):
            return subprocess.run(["git", "-C", str(root), "-c", "user.email=t@example.invalid", "-c", "user.name=T",
                                   *arguments], capture_output=True, text=True, check=True, env=environment
                                  ).stdout.strip()

        git("init", "-q")
        (root / ".github").mkdir()
        (root / ".github" / "change-scope.json").write_text(
            '{"schemaVersion": 1, "documentation": ["docs/**"]}', encoding="utf-8")
        (root / "docs").mkdir()
        (root / "docs" / "guide.md").write_text("Guide", encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "-m", "base")
        base = git("rev-parse", "HEAD")
        (root / "docs" / "guide.md").write_text("Changed guide", encoding="utf-8")
        git("commit", "-q", "-am", "docs")
        merge = git("rev-parse", "HEAD")
        policy = {"repository": "doka-labs/Example",
                  "qualification": {"gates": [{"name": "ci / Required", "kind": "protected-check", "workflow": CI}]}}
        env = {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_SHA": merge, "GITHUB_REPOSITORY": "doka-labs/Example",
               "GITHUB_WORKFLOW_REF": f"doka-labs/Example/{CI}@refs/pull/7/merge", "GITHUB_RUN_ID": "5"}
        event = {"pull_request": {"number": 7, "draft": False, "base": {"ref": "main", "sha": base},
                                  "head": {"sha": merge}}}
        jobs = [{"name": "ci / Required", "status": "completed", "conclusion": "success"}]

        # Act
        with mock.patch.object(qualification.policies, "check_pr_base"), \
                mock.patch.object(qualification, "run_jobs", return_value=jobs):
            tree, predicate = qualification.pr_predicate(None, policy, env, event, root)

        # Assert
        self.assertEqual(("docs", git("rev-parse", f"{base}^{{tree}}"), tree),
                         (predicate["scope"], predicate["baseTree"], predicate["tree"]))


class EvaluateTests(unittest.TestCase):
    def test_msbuild_runs_in_the_product_checkout(self):
        # Arrange
        from unittest import mock

        root = Path("/product")
        completed = mock.Mock(returncode=0, stdout='{"Properties": {"PackageId": "Doka.Core"}}')

        # Act
        with mock.patch.object(qualification.subprocess, "run", return_value=completed) as run:
            qualification.evaluate(root, root / "src/A/A.csproj", ["PackageId"])

        # Assert
        self.assertEqual(root, run.call_args.kwargs["cwd"])


class PullRequestCommandAuthorityTests(unittest.TestCase):
    """The pull request commands read main's policy of the previous schema while the checkout has the new one."""

    def setUp(self):
        from tools.release_lines.tests import test_coordinator

        self.coordinator = test_coordinator
        self.api = test_coordinator.FakeApi(test_coordinator.base_routes(
            test_coordinator.policy_bytes(test_coordinator.previous_schema)))

    def test_policy_check_accepts_the_base_line_of_main_in_the_previous_schema(self):
        # Arrange
        from tools.release_lines import __main__ as cli

        root = Path(tempfile.mkdtemp())
        (root / ".github").mkdir()
        (root / ".github" / "release-policy.json").write_bytes(self.coordinator.policy_bytes())
        (root / ".github" / "dependabot-template.yml").write_text("template\n", encoding="ascii")
        (root / ".github" / "dependabot.yml").write_text("rendered\n", encoding="ascii")

        # Act
        with patch.object(cli, "GitHub", return_value=self.api), \
                patch.object(cli.toolchain, "check", return_value={}), \
                patch.object(cli.dependabot, "render", return_value="rendered\n"):
            code = main(["check", "--root", str(root), "--repository", self.coordinator.REPOSITORY, "--line",
                         "refs/heads/main", "--pull-request"])

        # Assert
        self.assertEqual(0, code)

    def test_pr_qualification_takes_lines_and_gates_of_main_in_the_previous_schema(self):
        # Arrange
        from tools.release_lines import __main__ as cli

        root = Path(tempfile.mkdtemp())
        event = root / "event.json"
        event.write_text("{}", encoding="utf-8")
        environment = {"GITHUB_REPOSITORY": self.coordinator.REPOSITORY, "GITHUB_EVENT_PATH": str(event)}

        # Act
        with patch.dict(cli.os.environ, environment, clear=True), \
                patch.object(cli, "GitHub", return_value=self.api), \
                patch.object(cli.qualification, "pr_predicate", return_value=(TREE, {"schemaVersion": 1})) as predicate, \
                patch.object(cli.attestation, "tree_subject", return_value=root / "subject"):
            code = main(["pr-qualification", "--root", str(root), "--output", str(root)])

        # Assert
        self.assertEqual(0, code)
        self.assertEqual({"repository", "lines", "qualification"}, set(predicate.call_args.args[1]))

    def test_pr_qualification_takes_the_checkout_policy_while_main_has_none(self):
        # Arrange
        from tools.release_lines import __main__ as cli

        api = self._api_without_policy_on_main()
        root = self._checkout_with_policy()
        event = root / "event.json"
        event.write_text(json.dumps({"pull_request": {"base": {"ref": "main"}}}), encoding="utf-8")
        environment = {"GITHUB_REPOSITORY": self.coordinator.REPOSITORY, "GITHUB_EVENT_PATH": str(event)}

        # Act
        with patch.dict(cli.os.environ, environment, clear=True), \
                patch.object(cli, "GitHub", return_value=api), \
                patch.object(cli.qualification, "pr_predicate", return_value=(TREE, {"schemaVersion": 1})) as predicate, \
                patch.object(cli.attestation, "tree_subject", return_value=root / "subject"):
            code = main(["pr-qualification", "--root", str(root), "--output", str(root)])

        # Assert
        self.assertEqual(0, code)
        self.assertEqual(json.loads(self.coordinator.policy_bytes())["qualification"],
                         predicate.call_args.args[1]["qualification"])

    def test_pr_qualification_rejects_another_base_line_while_main_has_no_policy(self):
        # Arrange
        from tools.release_lines import __main__ as cli

        api = self._api_without_policy_on_main()
        root = self._checkout_with_policy()
        event = root / "event.json"
        event.write_text(json.dumps({"pull_request": {"base": {"ref": "maintenance/10.x"}}}), encoding="utf-8")
        environment = {"GITHUB_REPOSITORY": self.coordinator.REPOSITORY, "GITHUB_EVENT_PATH": str(event)}

        # Act
        with patch.dict(cli.os.environ, environment, clear=True), \
                patch.object(cli, "GitHub", return_value=api), \
                patch.object(cli.qualification, "pr_predicate", return_value=(TREE, {"schemaVersion": 1})) as predicate, \
                contextlib.redirect_stdout(io.StringIO()) as output, \
                contextlib.redirect_stderr(io.StringIO()) as errors:
            code = main(["pr-qualification", "--root", str(root), "--output", str(root)])

        # Assert
        self.assertNotEqual(0, code)
        self.assertIn("::error::Without a release policy on main, only main accepts pull requests.",
                      output.getvalue() + errors.getvalue())
        predicate.assert_not_called()

    def _api_without_policy_on_main(self):
        routes = self.coordinator.base_routes()
        routes[("GET", f"repos/{self.coordinator.REPOSITORY}/contents/.github/release-policy.json")] = GitHubError(
            "missing", code="github_http_error", http_status=404)

        return self.coordinator.FakeApi(routes)

    def _checkout_with_policy(self):
        root = Path(tempfile.mkdtemp())
        (root / ".github").mkdir()
        (root / ".github" / "release-policy.json").write_bytes(self.coordinator.policy_bytes())

        return root


if __name__ == "__main__":
    unittest.main()
