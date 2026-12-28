import json
import unittest

from tools.change_scope import scope
from tools.change_scope.tests.test_scope import POLICY, Repository, git
from tools.quality_dashboard.config import CONFIG_PATH

REPORT = "eng/report/render.py"
REDUCED = {**POLICY, "reduced": ["eng/report/*.py"]}
FIRST = {"id": "checks", "asset": "checks.html", "title": "Checks"}
SECOND = {"id": "suite", "asset": "suite.html", "title": "Suite"}
DASHBOARD = {"schemaVersion": 1, "enabled": True, "includePrereleases": True, "publishSourceText": False,
             "reports": [FIRST, SECOND]}


class ReducedScopeTests(unittest.TestCase):
    def setUp(self):
        self.repo = Repository(REDUCED)
        self.addCleanup(self.repo.close)

    def test_only_literal_directories_and_python_names_are_allowed(self):
        for value in (None, [], "eng/*.py", [1], [{}], ["eng/*.py", "eng/*.py"], ["*.py"], ["**/*.py"],
                      ["eng/**/render.py"], ["eng/*/*.py"], ["eng/../src/*.py"], ["/eng/*.py"], ["eng//*.py"],
                      [".github/*.py"], ["eng/*.json"], ["eng/*.PY"], ["eng/test?.py"], ["eng/*.py\n"]):
            with self.subTest(value=value):
                # Arrange
                self.repo.write(scope.POLICY_PATH, json.dumps({**POLICY, "reduced": value}))

                # Act
                with self.assertRaises(scope.ScopeError) as raised:
                    scope.load_policy(self.repo.root)

                # Assert
                self.assertIn("reduced", str(raised.exception))

    def test_policy_change_cannot_reduce_its_own_run(self):
        # Arrange
        self.repo.write(scope.POLICY_PATH, json.dumps({**POLICY, "reduced": [REPORT]}))
        self.repo.write(REPORT, "# New")

        # Act
        result = self.repo.classify()

        # Assert
        self.assertEqual("full", result["scope"])

    def test_duplicate_reduced_field_cannot_replace_the_reviewed_list(self):
        # Arrange
        self.repo.write(scope.POLICY_PATH, '{"schemaVersion":1,"documentation":["docs/**"],'
                        '"reduced":["eng/report/*.py"],"reduced":["other/*.py"]}')

        # Act
        with self.assertRaises(scope.ScopeError) as raised:
            scope.load_policy(self.repo.root)

        # Assert
        self.assertIn("repeats the name reduced", str(raised.exception))

    def test_linked_policy_is_not_an_independent_declaration(self):
        # Arrange
        path = self.repo.root / scope.POLICY_PATH
        path.unlink()
        self.repo.write(REPORT, json.dumps(REDUCED))
        path.symlink_to("../" + REPORT)

        # Act
        with self.assertRaises(scope.ScopeError) as raised:
            scope.load_policy(self.repo.root)

        # Assert
        self.assertIn("symbolic link", str(raised.exception))

    def test_regular_policy_below_a_linked_github_directory_is_rejected(self):
        # Arrange
        # WHY: is_symlink checks the final component. Keep the policy itself a regular file so
        # only the parent check can reject it. https://docs.python.org/3/library/pathlib.html#pathlib.Path.is_symlink
        directory = (self.repo.root / scope.POLICY_PATH).parent
        target = directory.rename(self.repo.root / "settings")
        directory.symlink_to(target.name, target_is_directory=True)

        # Act
        with self.assertRaises(scope.ScopeError) as raised:
            scope.load_policy(self.repo.root)

        # Assert
        self.assertIn("symbolic link", str(raised.exception))

    def test_docs_then_mixed_then_product_on_the_same_branch(self):
        # Arrange
        self.repo.write("docs/guide.md", "Updated")
        docs = self.repo.commit()
        self.repo.write(REPORT, "# New")
        mixed = self.repo.commit()
        self.repo.write("src/Core/Code.cs", "class Changed {}")
        product = self.repo.commit()

        # Act
        scopes = [scope.classify(self.repo.root, self.repo.base, head)["scope"] for head in (docs, mixed, product)]

        # Assert
        self.assertEqual(["docs", "reduced", "full"], scopes)

    def test_exact_filename_does_not_cover_siblings(self):
        # Arrange
        self.repo.write(scope.POLICY_PATH, json.dumps({**POLICY, "reduced": [REPORT]}))
        self.repo.base = self.repo.commit()
        self.repo.write(REPORT, "# New")
        first = self.repo.commit()
        self.repo.write("eng/report/second.py", "# Another")

        # Act
        exact = scope.classify(self.repo.root, self.repo.base, first)
        both = self.repo.classify()

        # Assert
        self.assertEqual(("reduced", "full"), (exact["scope"], both["scope"]))

    def test_direct_pattern_excludes_children_and_other_types(self):
        for name in ("eng/report/child/render.py", "eng/report/checks.json", "eng/report/render.PY"):
            with self.subTest(path=name):
                # Arrange
                self.repo.base = git(self.repo.root, "rev-parse", "HEAD")
                self.repo.write(name, "Change")

                # Act
                result = self.repo.classify()

                # Assert
                self.assertEqual("full", result["scope"])

    def test_full_path_beyond_diagnostic_limit_still_counts(self):
        # Arrange
        for index in range(21):
            self.repo.write(f"eng/report/page{index}.py", "# New")
        self.repo.write("src/Core/Code.cs", "class Changed {}")

        # Act
        result = self.repo.classify()

        # Assert
        self.assertEqual(("full", 22, 20), (result["scope"], result["paths"], len(result["nonDocumentation"])))

    def test_rename_into_report_directory_checks_old_path(self):
        # Arrange
        self.repo.write(REPORT, "class C { }")
        (self.repo.root / "src/Core/Code.cs").unlink()

        # Act
        result = self.repo.classify()

        # Assert
        self.assertEqual("full", result["scope"])

    def test_build_inputs_take_priority_over_both_exceptions(self):
        # Arrange
        self.repo.write("src/Core/Core.csproj", '<Project><ItemGroup><Content Include="../../eng/report/*.py" />'
                        '<Content Include="../../.github/quality-dashboard.json" /></ItemGroup></Project>')
        self.repo.write(CONFIG_PATH, json.dumps(DASHBOARD))
        self.repo.base = self.repo.commit()
        self.repo.write(REPORT, "# New")
        script = self.repo.commit()
        self.repo.write(CONFIG_PATH, json.dumps({**DASHBOARD, "reports": [SECOND, FIRST]}))
        dashboard = self.repo.commit()

        # Act
        python = scope.classify(self.repo.root, self.repo.base, script)
        titles = scope.classify(self.repo.root, script, dashboard)

        # Assert
        self.assertEqual(("full", "full"), (python["scope"], titles["scope"]))

    def test_task_parameters_with_computed_names_protect_both_exceptions(self):
        for script in ("$(Script).py", "$(File)", "$(Script)%2Epy"):
            with self.subTest(script=script):
                # Arrange
                self.repo.write("src/Core/Core.csproj", "<Project><PropertyGroup>"
                                "<Script>render</Script><File>render.py</File><Settings>quality-dashboard</Settings>"
                                '</PropertyGroup><Target Name="Build">'
                                f'<ReadLinesFromFile File="../../eng/report/{script}" />'
                                '<ReadLinesFromFile File="../../.github/$(Settings).json" /></Target></Project>')
                self.repo.write(CONFIG_PATH, json.dumps(DASHBOARD))
                self.repo.write(REPORT, "# Before")
                base = self.repo.commit()
                self.repo.write(REPORT, "# After")
                changed = self.repo.commit()
                self.repo.write(CONFIG_PATH, json.dumps({**DASHBOARD, "reports": [SECOND, FIRST]}))
                reordered = self.repo.commit()
                self.repo.write("eng/report/other.py", f"# Unrelated to {script}")
                sibling = self.repo.commit()

                # Act
                results = [scope.classify(self.repo.root, old, new)["scope"]
                           for old, new in ((base, changed), (changed, reordered), (reordered, sibling))]

                # Assert
                self.assertEqual(["full", "full", "reduced"], results)

    def test_task_reading_a_file_named_by_a_property_function_requires_full_ci(self):
        # Arrange
        # WHY: MSBuild evaluates Concat to "render". A literal property would let ordinary
        # substitution find the file even if the fallback for computed task inputs disappeared.
        # https://learn.microsoft.com/visualstudio/msbuild/property-functions#static-property-functions
        self.repo.write("src/Core/Core.csproj", "<Project><PropertyGroup>"
                        "<Script>$([System.String]::Concat('ren', 'der'))</Script>"
                        '</PropertyGroup><Target Name="Build">'
                        '<ReadLinesFromFile File="../../eng/report/$(Script).py" /></Target></Project>')
        self.repo.write(REPORT, "# Before")
        self.repo.base = self.repo.commit()
        self.repo.write(REPORT, "# After")

        # Act
        result = self.repo.classify()

        # Assert
        self.assertEqual("full", result["scope"])

    def test_unknown_task_directory_protects_only_the_named_script(self):
        # Arrange
        # WHY: The caller can supply -p:Dir=../../eng/report without declaring Dir in the project.
        # The literal file name still rules out other scripts in that directory.
        # https://learn.microsoft.com/visualstudio/msbuild/msbuild-properties#global-properties
        self.repo.write("src/Core/Core.csproj", '<Project><Target Name="Build">'
                        '<ReadLinesFromFile File="$(Dir)/render.py" /></Target></Project>')
        self.repo.write(REPORT, "# Before")
        base = self.repo.commit()
        self.repo.write(REPORT, "# After")
        changed = self.repo.commit()
        self.repo.write("eng/report/other.py", "# Unrelated")
        sibling = self.repo.commit()

        # Act
        script = scope.classify(self.repo.root, base, changed)
        other = scope.classify(self.repo.root, changed, sibling)

        # Assert
        self.assertEqual(("full", "reduced"), (script["scope"], other["scope"]))

    def test_task_and_command_can_receive_the_computed_path_through_a_property(self):
        for task in ('<ReadLinesFromFile File="$(Report)" />', '<Exec Command="python3 %22$(Report)%22" />',
                     '<ReadLinesFromFile File="$(Alias)" />', '<ReadLinesFromFile File="../../eng/$(Part).py" />',
                     '<Exec Command="python3 $(Quote)../../eng/$(Part).py$(Quote)" />',
                     '<Exec Command="python3 $(Quote)../../eng/report/render.py$(Quote)" />'):
            with self.subTest(task=task):
                # Arrange
                self.repo.write("src/Core/Core.csproj", "<Project><PropertyGroup><Script>render</Script>"
                                "<Report>../../eng/report/$(Script).py</Report><Alias>$(Report)</Alias>"
                                "<Part>report/render</Part><Quote>%22</Quote></PropertyGroup>"
                                f'<Target Name="Build">{task}</Target></Project>')
                self.repo.write(REPORT, "# Before")
                self.repo.base = self.repo.commit()
                (self.repo.root / REPORT).unlink()

                # Act
                result = self.repo.classify()

                # Assert
                self.assertEqual("full", result["scope"])

    def test_release_notes_url_does_not_make_every_file_a_build_input(self):
        # Arrange
        # WHY: The products use this NuGet metadata with a version set by the build.
        # https://learn.microsoft.com/nuget/reference/msbuild-targets#pack-target
        self.repo.write("src/Directory.Build.props", "<Project><PropertyGroup>"
                        "<PackageReleaseNotes>$(RepositoryUrl)/releases/tag/v$(Version)</PackageReleaseNotes>"
                        "</PropertyGroup></Project>")
        self.repo.write("eng/pack.sh", "dotnet pack -p:Version=1.2.3")
        base = self.repo.commit()
        self.repo.write("docs/guide.md", "Updated")
        docs = self.repo.commit()
        self.repo.write(REPORT, "# New")
        script = self.repo.commit()

        # Act
        guide = scope.classify(self.repo.root, base, docs)
        report = scope.classify(self.repo.root, base, script)

        # Assert
        self.assertEqual(("docs", "reduced"), (guide["scope"], report["scope"]))

    def test_exec_unescapes_quotes_and_separators_before_reading_the_arguments(self):
        for argument in ("%22../../eng/report/render.py%22", "..%2f..%2Feng%2Freport%2Frender.py",
                         "..%5C..%5ceng%5Creport%5crender.py",
                         "%27../../eng/report/$(Script).py%27", "--file=%22../../eng/report/render.py%22"):
            with self.subTest(argument=argument):
                # Arrange
                self.repo.write("src/Core/Core.csproj", "<Project><PropertyGroup><Script>render</Script>"
                                '</PropertyGroup><Target Name="Build">'
                                f'<Exec Command="python3 {argument}" /></Target></Project>')
                self.repo.write(REPORT, "# Before")
                self.repo.base = self.repo.commit()
                self.repo.write(REPORT, "# After")

                # Act
                result = self.repo.classify()

                # Assert
                self.assertEqual("full", result["scope"])

    def test_excessive_or_recursive_task_expansion_requires_full_checks(self):
        for definition in ("$(Part)x", "$(Part)$(Part)"):
            with self.subTest(definition=definition):
                # Arrange
                self.repo.write("src/Core/Core.csproj", f"<Project><PropertyGroup><Part>{definition}</Part>"
                                '</PropertyGroup><Target Name="Build">'
                                '<Exec Command="python3 $(Part)" /></Target></Project>')
                self.repo.base = self.repo.commit()
                self.repo.write(REPORT, f"# {definition}")

                # Act
                result = self.repo.classify()

                # Assert
                self.assertEqual("full", result["scope"])

    def test_file_below_project_is_not_reduced(self):
        # Arrange
        self.repo.write(scope.POLICY_PATH, json.dumps({**POLICY, "reduced": ["src/Core/*.py"]}))
        self.repo.base = self.repo.commit()
        self.repo.write("src/Core/helper.py", "# New")

        # Act
        result = self.repo.classify()

        # Assert
        self.assertEqual("full", result["scope"])

    def test_removal_of_declared_script_still_runs_its_checks(self):
        # Arrange
        self.repo.write(REPORT, "# Old")
        self.repo.base = self.repo.commit()
        (self.repo.root / REPORT).unlink()

        # Act
        result = self.repo.classify()

        # Assert
        self.assertEqual("reduced", result["scope"])

    def test_unchanged_mode_and_new_content_only_for_modifications(self):
        # Arrange
        self.repo.write(REPORT, "# Before")
        self.repo.base = self.repo.commit()
        self.repo.write(REPORT, "# After")
        updated = self.repo.commit()
        git(self.repo.root, "config", "core.filemode", "true")
        (self.repo.root / REPORT).chmod(0o755)
        executable = self.repo.commit()
        (self.repo.root / REPORT).unlink()
        (self.repo.root / REPORT).symlink_to("../../README.md")
        link = self.repo.commit()
        (self.repo.root / REPORT).unlink()
        self.repo.write(REPORT, "# Restored")
        restored = self.repo.commit()

        # Act
        changes = [(self.repo.base, updated), (updated, executable), (executable, link), (link, restored)]
        scopes = [scope.classify(self.repo.root, base, head)["scope"] for base, head in changes]

        # Assert
        self.assertEqual(["reduced", "full", "full", "full"], scopes)


class DashboardScopeTests(unittest.TestCase):
    def setUp(self):
        self.repo = Repository(REDUCED)
        self.addCleanup(self.repo.close)
        self.repo.write(CONFIG_PATH, json.dumps(DASHBOARD))
        self.repo.base = self.repo.commit()

    def test_titles_order_and_python_use_the_compared_trees(self):
        # Arrange
        self.repo.write(CONFIG_PATH, json.dumps({**DASHBOARD, "reports": [{**FIRST, "title": "New"}, SECOND]}))
        title = self.repo.commit()
        self.repo.write(CONFIG_PATH, json.dumps({**DASHBOARD, "reports": [SECOND, FIRST]}))
        self.repo.write(REPORT, "# New")
        mixed = self.repo.commit()
        self.repo.write(CONFIG_PATH, json.dumps({**DASHBOARD, "reportLinkHosts": ["example.org"]}))
        latest = self.repo.commit()

        # Act
        changes = [(self.repo.base, title), (title, mixed), (mixed, latest)]
        scopes = [scope.classify(self.repo.root, git(self.repo.root, "rev-parse", base + "^{tree}"),
                                 git(self.repo.root, "rev-parse", head + "^{tree}"))["scope"]
                  for base, head in changes]

        # Assert
        self.assertEqual(["reduced", "reduced", "full"], scopes)

    def test_other_settings_and_report_identity_stay_full(self):
        for changes in ({"reports": [FIRST]}, {"reports": [{**FIRST, "id": "new"}, SECOND]},
                        {"reports": [{**FIRST, "asset": "new.html"}, SECOND]},
                        {"reports": [{**FIRST, "asset": SECOND["asset"]}, {**SECOND, "asset": FIRST["asset"]}]},
                        {"includePrereleases": False}, {"publishSourceText": True}, {"reportLinkHosts": ["test.org"]}):
            with self.subTest(changes=changes):
                # Arrange
                self.repo.write(CONFIG_PATH, json.dumps({**DASHBOARD, **changes}))

                # Act
                result = self.repo.classify()

                # Assert
                self.assertEqual("full", result["scope"])

    def test_added_or_deleted_dashboard_stays_full(self):
        # Arrange
        (self.repo.root / CONFIG_PATH).unlink()
        deleted = self.repo.commit()

        # Act
        removal = scope.classify(self.repo.root, self.repo.base, deleted)
        addition = scope.classify(self.repo.root, deleted, self.repo.base)

        # Assert
        self.assertEqual(("full", "full"), (removal["scope"], addition["scope"]))

    def test_setting_change_cannot_be_hidden_by_later_reversal(self):
        # Arrange
        self.repo.write(CONFIG_PATH, json.dumps({**DASHBOARD, "publishSourceText": True}))
        historical = self.repo.commit()
        self.repo.write(CONFIG_PATH, json.dumps({**DASHBOARD, "reports": [SECOND, FIRST]}))
        latest = self.repo.commit()

        # Act
        earlier = scope.classify(self.repo.root, self.repo.base, historical)
        later = scope.classify(self.repo.root, historical, latest)

        # Assert
        self.assertEqual(("full", "full"), (earlier["scope"], later["scope"]))

    def test_dashboard_without_a_report_change_has_no_exception(self):
        # Arrange
        self.repo.write(CONFIG_PATH, json.dumps(DASHBOARD, indent=2))

        # Act
        result = self.repo.classify()

        # Assert
        self.assertEqual("full", result["scope"])

    def test_invalid_old_configuration_can_be_repaired_in_full_run(self):
        # Arrange
        self.repo.write(CONFIG_PATH, "{}")
        old = self.repo.commit()
        self.repo.write(CONFIG_PATH, json.dumps(DASHBOARD))
        valid = self.repo.commit()

        # Act
        result = scope.classify(self.repo.root, old, valid)

        # Assert
        self.assertEqual("full", result["scope"])

    def test_invalid_new_dashboard_stops_classification(self):
        # Arrange
        self.repo.write(CONFIG_PATH, json.dumps({**DASHBOARD, "reports": [FIRST, FIRST]}))

        # Act
        with self.assertRaises(scope.ScopeError) as raised:
            self.repo.classify()

        # Assert
        self.assertIn("Duplicate report", str(raised.exception))

    def test_without_opt_in_even_titles_and_python_stay_full(self):
        # Arrange
        self.repo.write(scope.POLICY_PATH, json.dumps(POLICY))
        self.repo.base = self.repo.commit()
        self.repo.write(CONFIG_PATH, json.dumps({**DASHBOARD, "reports": [SECOND, FIRST]}))
        title = self.repo.commit()
        self.repo.write(REPORT, "# New")
        script = self.repo.commit()

        # Act
        titles = scope.classify(self.repo.root, self.repo.base, title)
        python = scope.classify(self.repo.root, title, script)

        # Assert
        self.assertEqual(("full", "full"), (titles["scope"], python["scope"]))
