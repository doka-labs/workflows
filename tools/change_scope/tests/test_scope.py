import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path, PurePosixPath

from tools.change_scope import scope

POLICY = {"schemaVersion": 1, "documentation": ["docs/**", "*.md", "**/*.md"]}
PROJECT = ('<Project Sdk="Microsoft.NET.Sdk"><ItemGroup>'
           '<None Include="..\\..\\README.md" Pack="true" PackagePath="/" /></ItemGroup></Project>')


# WHY: The test repositories must not inherit signing, hooks or templates from the machine's Git configuration.
ISOLATED = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(root, *arguments):
    completed = subprocess.run(["git", "-C", str(root), *arguments], capture_output=True, text=True, check=True,
                               env=ISOLATED)
    return completed.stdout.strip()


class Repository:
    def __init__(self, policy=POLICY):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        git(self.root, "init", "-q")
        git(self.root, "config", "user.email", "test@example.invalid")
        git(self.root, "config", "user.name", "Test")
        if policy is not None:
            self.write(".github/change-scope.json", json.dumps(policy))

        self.write("src/Core/Core.csproj", PROJECT)
        self.write("src/Core/Code.cs", "class C { }")
        self.write("README.md", "# Readme")
        self.write("docs/guide.md", "Guide")
        self.base = self.commit()

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def commit(self):
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "change", "--allow-empty")
        return git(self.root, "rev-parse", "HEAD")

    def classify(self):
        return scope.classify(self.root, self.base, self.commit())

    def close(self):
        self.directory.cleanup()


class ClassifyTests(unittest.TestCase):
    def setUp(self):
        self.repository = Repository()
        self.addCleanup(self.repository.close)

    def test_documentation_change_is_docs(self):
        # Arrange
        self.repository.write("docs/guide.md", "Changed guide")

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual("docs", result["scope"])

    def test_packed_readme_is_full(self):
        # Arrange
        self.repository.write("README.md", "# Changed readme")

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual(("full", ["README.md"]), (result["scope"], result["nonDocumentation"]))

    def test_source_with_documentation_is_full(self):
        # Arrange
        self.repository.write("docs/guide.md", "Changed guide")
        self.repository.write("src/Core/Code.cs", "class D { }")

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual(("full", ["src/Core/Code.cs"]), (result["scope"], result["nonDocumentation"]))

    def test_policy_change_is_full_even_when_listed(self):
        # Arrange
        self.repository.write(".github/change-scope.json", json.dumps(
            {"schemaVersion": 1, "documentation": ["**/*"]}))

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual("full", result["scope"])

    def test_rename_out_of_documentation_is_full(self):
        # Arrange
        git(self.repository.root, "mv", "docs/guide.md", "src/Core/guide.md")

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual(("full", ["src/Core/guide.md"]),
                         (result["scope"], [path for path in result["nonDocumentation"]]))

    def test_unlisted_path_is_full(self):
        # Arrange
        self.repository.write("LICENSE", "license")

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual(("full", ["LICENSE"]), (result["scope"], result["nonDocumentation"]))

    def test_empty_change_is_full(self):
        # Arrange
        repository = self.repository

        # Act
        result = repository.classify()

        # Assert
        self.assertEqual("full", result["scope"])


class PolicyTests(unittest.TestCase):
    def test_only_integer_version_one_is_supported(self):
        for version in (True, 1.0, "1", None, 2):
            with self.subTest(version=version):
                # Arrange
                repository = Repository(policy={**POLICY, "schemaVersion": version})
                self.addCleanup(repository.close)

                # Act
                with self.assertRaises(scope.ScopeError) as raised:
                    scope.load_policy(repository.root)

                # Assert
                self.assertIn("schemaVersion", str(raised.exception))

    def test_missing_policy_makes_every_change_full(self):
        # Arrange
        repository = Repository(policy=None)
        self.addCleanup(repository.close)
        repository.write("docs/guide.md", "Changed guide")

        # Act
        result = repository.classify()

        # Assert
        self.assertEqual("full", result["scope"])

    def test_parent_directory_pattern_fails(self):
        # Arrange
        repository = Repository(policy={"schemaVersion": 1, "documentation": ["../docs/**"]})
        self.addCleanup(repository.close)

        # Act
        with self.assertRaises(scope.ScopeError) as raised:
            scope.load_policy(repository.root)

        # Assert
        self.assertIn("relative path patterns", str(raised.exception))


class RemovedInputTests(unittest.TestCase):
    def setUp(self):
        self.repository = Repository()
        self.addCleanup(self.repository.close)
        self.guide = self.repository.root / "docs/guide.md"

    def prepare_copy(self, source="docs/guide.md"):
        self.repository.write("src/Core.csproj", '<Project><Target Name="Notes">'
                              f'<Copy SourceFiles="$(MSBuildThisFileDirectory)../{source}" '
                              'DestinationFolder="out/" /></Target></Project>')
        self.repository.base = self.repository.commit()

    def test_deleted_task_input_is_full(self):
        # Arrange
        self.prepare_copy()
        self.guide.unlink()

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual("full", result["scope"])
        self.assertEqual(["docs/guide.md"], result["nonDocumentation"])

    def test_rename_between_documentation_paths_protects_the_old_input(self):
        # Arrange
        self.prepare_copy()
        self.guide.rename(self.guide.with_name("other.md"))

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual("full", result["scope"])
        self.assertEqual(2, result["paths"])
        self.assertEqual(["docs/guide.md"], result["nonDocumentation"])

    def test_last_document_removed_from_a_referenced_directory_is_full(self):
        # Arrange
        self.repository.write("src/Core.csproj", '<Project><PropertyGroup>'
                              '<InputRoot>$(MSBuildProjectDirectory)/../docs</InputRoot>'
                              '</PropertyGroup></Project>')
        self.repository.base = self.repository.commit()
        self.guide.unlink()
        self.guide.parent.rmdir()

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual("full", result["scope"])
        self.assertEqual(["docs/guide.md"], result["nonDocumentation"])

    def test_deleted_input_reached_through_a_directory_link_is_full(self):
        # Arrange
        (self.repository.root / "manual").symlink_to("docs", target_is_directory=True)
        self.prepare_copy("manual/guide.md")
        self.guide.unlink()

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual("full", result["scope"])

    def test_removed_input_through_a_link_to_the_repository_root_is_full(self):
        # Arrange
        (self.repository.root / "alias").symlink_to(".", target_is_directory=True)
        self.prepare_copy("alias/docs/guide.md")
        self.guide.rename(self.guide.with_name("other.md"))

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual("full", result["scope"])
        self.assertEqual(["docs/guide.md"], result["nonDocumentation"])

    def test_link_to_the_repository_root_does_not_protect_unrelated_documents(self):
        # Arrange
        (self.repository.root / "alias").symlink_to(".", target_is_directory=True)
        self.prepare_copy("alias/docs/guide.md")
        self.repository.write("docs/other.md", "Other")

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual("docs", result["scope"])

    def test_task_input_replaced_by_a_directory_keeps_the_old_file_protected(self):
        # Arrange
        self.prepare_copy()
        self.guide.unlink()
        self.repository.write("docs/guide.md/notes.md", "Notes")

        # Act
        result = self.repository.classify()

        # Assert
        self.assertIn("docs/guide.md", result["nonDocumentation"])

    def test_rename_of_unrelated_documentation_stays_docs(self):
        # Arrange
        self.repository.write("docs/other.md", "Other")
        self.prepare_copy()
        self.guide.with_name("other.md").rename(self.guide.with_name("notes.md"))

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual("docs", result["scope"])
        self.assertEqual(2, result["paths"])


class PackedFileTests(unittest.TestCase):
    def test_unresolved_property_packs_every_file_of_that_name(self):
        # Arrange
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "src").mkdir()
        (root / "src" / "Directory.Build.props").write_text(
            '<Project><ItemGroup><None Include="$(RepositoryRoot)NOTICE.md" Pack="true" /></ItemGroup></Project>',
            encoding="utf-8")

        # Act
        inputs = scope.build_inputs(root)

        # Assert
        self.assertFalse(scope.is_documentation("docs/NOTICE.md", ["docs/**"], inputs))


class BuildInputTests(unittest.TestCase):
    def setUp(self):
        self.repository = Repository()
        self.addCleanup(self.repository.close)

    def test_embedded_documentation_glob_is_full(self):
        # Arrange
        # The path is relative to the importing project src/Core, as MSBuild resolves it.
        self.repository.write("src/Directory.Build.props", '<Project><ItemGroup>'
                              '<EmbeddedResource Include="../../docs/**/*.md" /></ItemGroup></Project>')
        self.repository.base = self.repository.commit()
        self.repository.write("docs/guide.md", "Changed guide")

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual("full", result["scope"])

    def test_packed_root_readme_is_a_build_input(self):
        # Arrange
        root = self.repository.root

        # Act
        inputs = scope.build_inputs(root)

        # Assert
        self.assertEqual(({"README.md"}, {"src/Core"}), (inputs["paths"], inputs["directories"]))


class ProjectDirectoryPropertyTests(unittest.TestCase):
    def test_project_directory_readme_leaves_other_readmes_documentation(self):
        # Arrange
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "src").mkdir()
        (root / "src" / "Directory.Build.props").write_text(
            '<Project><ItemGroup><None Include="$(MSBuildProjectDirectory)/README.md" Pack="true" />'
            "</ItemGroup></Project>", encoding="utf-8")

        # Act
        inputs = scope.build_inputs(root)

        # Assert
        self.assertTrue(scope.is_documentation("docs/README.md", ["docs/**"], inputs))


class ProjectDirectoryEscapeTests(unittest.TestCase):
    def setUp(self):
        self.repository = Repository()
        self.addCleanup(self.repository.close)

    def classify_with(self, include, changed):
        self.repository.write("src/Directory.Build.props",
                              f'<Project><ItemGroup><AdditionalFiles Include="{include}" /></ItemGroup></Project>')
        self.repository.write(changed, "rules")
        self.repository.base = self.repository.commit()
        self.repository.write(changed, "changed rules")
        return self.repository.classify()

    def test_project_relative_path_out_of_the_project_is_full(self):
        # Arrange
        include = "$(MSBuildProjectDirectory)/../../docs/rules.md"

        # Act
        result = self.classify_with(include, "docs/rules.md")

        # Assert
        self.assertEqual(("full", ["docs/rules.md"]), (result["scope"], result["nonDocumentation"]))

    def test_project_relative_glob_out_of_the_project_is_full(self):
        # Arrange
        include = "$(MSBuildProjectDirectory)\\..\\..\\docs\\**\\*.md"

        # Act
        result = self.classify_with(include, "docs/analyzers/rules.md")

        # Assert
        self.assertEqual("full", result["scope"])


class ImportedRelativePathTests(unittest.TestCase):
    def setUp(self):
        self.repository = Repository()
        self.addCleanup(self.repository.close)

    def classify_with(self, include):
        self.repository.write("build/Inputs.props",
                              f'<Project><ItemGroup><AdditionalFiles Include="{include}" /></ItemGroup></Project>')
        self.repository.base = self.repository.commit()
        self.repository.write("docs/guide.md", "Changed guide")
        return self.repository.classify()

    def test_imported_relative_path_resolves_from_the_project(self):
        # Arrange
        include = "../../docs/guide.md"

        # Act
        result = self.classify_with(include)

        # Assert
        self.assertEqual(("full", ["docs/guide.md"]), (result["scope"], result["nonDocumentation"]))

    def test_property_inside_an_imported_path_is_full(self):
        # Arrange
        include = "../../$(DocDir)/guide.md"

        # Act
        result = self.classify_with(include)

        # Assert
        self.assertEqual(("full", ["docs/guide.md"]), (result["scope"], result["nonDocumentation"]))

    def test_property_inside_a_project_path_is_full(self):
        # Arrange
        self.repository.write("src/Core/Core.csproj", '<Project Sdk="Microsoft.NET.Sdk"><ItemGroup>'
                              '<AdditionalFiles Include="../../$(DocDir)/guide.md" /></ItemGroup></Project>')
        self.repository.base = self.repository.commit()
        self.repository.write("docs/guide.md", "Changed guide")

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual("full", result["scope"])

    def test_this_file_directory_resolves_from_the_imported_file(self):
        # Arrange
        include = "$(MSBuildThisFileDirectory)../docs/guide.md"

        # Act
        result = self.classify_with(include)

        # Assert
        self.assertEqual("full", result["scope"])


class MSBuildReachTests(unittest.TestCase):
    def setUp(self):
        self.repository = Repository()
        self.addCleanup(self.repository.close)

    def change_after(self, files, changed):
        for path, text in files.items():
            self.repository.write(path, text)

        self.repository.base = self.repository.commit()
        self.repository.write(changed, "changed")
        return self.repository.classify()

    def test_literal_path_through_a_symlink_is_full(self):
        # Arrange
        (self.repository.root / "linked-docs").symlink_to("docs", target_is_directory=True)
        files = {"build/Inputs.props": '<Project><ItemGroup><AdditionalFiles Include="../../linked-docs/guide.md" />'
                                       "</ItemGroup></Project>"}

        # Act
        result = self.change_after(files, "docs/guide.md")

        # Assert
        self.assertEqual("full", result["scope"])

    def test_glob_through_a_symlink_is_full(self):
        # Arrange
        (self.repository.root / "linked-docs").symlink_to("docs", target_is_directory=True)
        files = {"build/Inputs.props": '<Project><ItemGroup><AdditionalFiles Include="../../linked-docs/**/*.md" />'
                                       "</ItemGroup></Project>"}

        # Act
        result = self.change_after(files, "docs/reference/guide.md")

        # Assert
        self.assertEqual("full", result["scope"])

    def test_glob_through_a_link_to_the_repository_root_is_full(self):
        # Arrange
        (self.repository.root / "alias").symlink_to(".", target_is_directory=True)
        files = {"build/Inputs.props": '<Project><ItemGroup><AdditionalFiles Include="../../alias/docs/**/*.md" />'
                                       "</ItemGroup></Project>"}

        # Act
        result = self.change_after(files, "docs/reference/guide.md")

        # Assert
        self.assertEqual("full", result["scope"])

    def test_glob_after_a_property_is_full(self):
        # Arrange
        files = {"build/Inputs.props": '<Project><ItemGroup><AdditionalFiles Include="../../$(DocDir)/**/*.md" />'
                                       "</ItemGroup></Project>"}

        # Act
        result = self.change_after(files, "docs/reference/guide.md")

        # Assert
        self.assertEqual("full", result["scope"])

    def test_shared_project_items_are_read(self):
        # Arrange
        # Shared projects name their files from their own folder, as Visual Studio writes them.
        files = {"shared/Shared.projitems": "<Project><ItemGroup>"
                                            '<EmbeddedResource Include="$(MSBuildThisFileDirectory)../docs/guide.md" />'
                                            "</ItemGroup></Project>"}

        # Act
        result = self.change_after(files, "docs/guide.md")

        # Assert
        self.assertEqual("full", result["scope"])

    def test_file_named_by_a_property_is_full(self):
        # Arrange
        files = {"src/Directory.Build.props": "<Project><PropertyGroup>"
                                              "<CodeAnalysisRuleSet>../../docs/rules.md</CodeAnalysisRuleSet>"
                                              "</PropertyGroup></Project>",
                 "docs/rules.md": "rules"}

        # Act
        result = self.change_after(files, "docs/rules.md")

        # Assert
        self.assertEqual("full", result["scope"])

    def test_analyzer_configuration_is_never_documentation(self):
        # Arrange
        files = {"docs/analyzers.globalconfig": "is_global = true"}

        # Act
        result = self.change_after(files, "docs/analyzers.globalconfig")

        # Assert
        self.assertEqual("full", result["scope"])

    def test_unreferenced_documentation_stays_docs(self):
        # Arrange
        files = {"build/Inputs.props": '<Project><ItemGroup><AdditionalFiles Include="../../assets/rules/*.txt" />'
                                       "</ItemGroup></Project>"}

        # Act
        result = self.change_after(files, "docs/reference/guide.md")

        # Assert
        self.assertEqual("docs", result["scope"])


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        self.repository = Repository()
        self.addCleanup(self.repository.close)

    def change_after(self, files, changed="docs/guide.md"):
        for path, text in files.items():
            self.repository.write(path, text)

        self.repository.base = self.repository.commit()
        self.repository.write(changed, "changed")
        return self.repository.classify()

    def test_escaped_file_name_is_full(self):
        # Arrange
        files = {"build/Inputs.props": '<Project><ItemGroup><AdditionalFiles Include="$(DocRoot)guide%3Bv2.md" />'
                                       "</ItemGroup></Project>", "docs/guide;v2.md": "guide"}

        # Act
        result = self.change_after(files, "docs/guide;v2.md")

        # Assert
        self.assertEqual("full", result["scope"])

    def test_property_file_name_is_full(self):
        # Arrange
        files = {"build/Inputs.props": "<Project><PropertyGroup><DocName>custom-name.md</DocName></PropertyGroup>"
                                       '<ItemGroup><AdditionalFiles Include="../../docs/$(DocName)" /></ItemGroup>'
                                       "</Project>", "docs/custom-name.md": "custom"}

        # Act
        result = self.change_after(files, "docs/custom-name.md")

        # Assert
        self.assertEqual("full", result["scope"])

    def test_stem_after_a_property_nothing_sets_names_no_tracked_file(self):
        # Arrange
        files = {"build/Inputs.props": "<Project><PropertyGroup><DocStem>custom-name</DocStem></PropertyGroup>"
                                       '<ItemGroup><AdditionalFiles Include="$(RepositoryDocs)$(DocStem).md" />'
                                       "</ItemGroup></Project>", "notes/custom-name.md": "custom"}
        self.repository.write(".github/change-scope.json", json.dumps(
            {"schemaVersion": 1, "documentation": ["docs/**", "notes/**", "*.md", "**/*.md"]}))

        # Act
        result = self.change_after(files, "notes/custom-name.md")

        # Assert
        self.assertEqual("docs", result["scope"])

    def test_prose_naming_a_property_does_not_set_it(self):
        # Arrange
        files = {"build/Inputs.props": '<Project><ItemGroup><AdditionalFiles Include="$(RepositoryDocs)notes.md" />'
                                       "</ItemGroup></Project>",
                 "docs/properties.md": "RepositoryDocs: a property discussed here, never set",
                 "docs/properties.txt": "RepositoryDocs = the folder of the guides",
                 "CONTRIBUTING.md": "Set RepositoryDocs=docs/ to move the guides."}

        # Act
        result = self.change_after(files)

        # Assert
        self.assertEqual(("docs", []), (result["scope"], result["nonDocumentation"]))

    def test_protected_file_below_a_documentation_path_sets_a_property(self):
        # Arrange
        files = {"build/Inputs.props": '<Project><ItemGroup><AdditionalFiles Include="$(RepositoryDocs)notes.md" />'
                                       "</ItemGroup></Project>",
                 "docs/build.sh": 'dotnet build -p:RepositoryDocs="$PWD/docs/"'}

        # Act
        result = self.change_after(files)

        # Assert
        self.assertEqual(("full", ["docs/guide.md"]), (result["scope"], result["nonDocumentation"]))

    def test_stem_after_a_property_a_script_sets_is_full(self):
        # Arrange
        files = {"build/Inputs.props": "<Project><PropertyGroup><DocStem>custom-name</DocStem></PropertyGroup>"
                                       '<ItemGroup><AdditionalFiles Include="$(RepositoryDocs)$(DocStem).md" />'
                                       "</ItemGroup></Project>", "notes/custom-name.md": "custom",
                 "eng/build.sh": 'dotnet build -p:RepositoryDocs="$PWD/notes/"'}
        self.repository.write(".github/change-scope.json", json.dumps(
            {"schemaVersion": 1, "documentation": ["docs/**", "notes/**", "*.md", "**/*.md"]}))

        # Act
        result = self.change_after(files, "notes/custom-name.md")

        # Assert
        self.assertEqual("full", result["scope"])

    def test_property_the_repository_never_sets_names_no_tracked_file(self):
        # Arrange
        files = {"Directory.Build.targets": "<Project><ItemGroup>"
                                            '<AllPublishItemsFullPathWithTargetPath Update="$(ProjectDepsFilePath)" />'
                                            "</ItemGroup></Project>"}

        # Act
        result = self.change_after(files, "docs/reference/guide.md")

        # Assert
        self.assertEqual("docs", result["scope"])

    def test_property_a_script_sets_names_any_file(self):
        # Arrange
        files = {"build/Inputs.props": '<Project><ItemGroup><AdditionalFiles Include="$(DocName)" />'
                                       "</ItemGroup></Project>",
                 "eng/build.sh": "dotnet build -p:DocName=reference.txt"}

        # Act
        result = self.change_after(files, "docs/reference/guide.md")

        # Assert
        self.assertEqual("full", result["scope"])

    def test_imported_project_file_resolves_from_the_importing_project(self):
        # Arrange
        files = {"build/Shared.proj": '<Project><ItemGroup><AdditionalFiles Include="../../manuals/x.txt" />'
                                      "</ItemGroup></Project>",
                 "build/Imported.csproj": '<Project><ItemGroup><AdditionalFiles Include="../../manuals/y.txt" />'
                                          "</ItemGroup></Project>"}
        for path, text in files.items():
            self.repository.write(path, text)

        self.repository.commit()

        # Act
        inputs = scope.build_inputs(self.repository.root)

        # Assert
        self.assertEqual({"manuals/x.txt", "manuals/y.txt"}, {path for path in inputs["paths"]
                                                              if path.startswith("manuals/")})

    def test_separator_after_this_file_directory_stays_relative(self):
        # Arrange
        files = {"build/Inputs.props": "<Project><ItemGroup>"
                                       '<AdditionalFiles Include="$(MSBuildThisFileDirectory)/../manuals/z.txt" />'
                                       "</ItemGroup></Project>"}
        for path, text in files.items():
            self.repository.write(path, text)

        self.repository.commit()

        # Act
        inputs = scope.build_inputs(self.repository.root)

        # Assert
        self.assertIn("manuals/z.txt", inputs["paths"])

    def test_task_reading_a_documentation_file_is_full(self):
        # Arrange
        files = {"build/Inputs.targets": '<Project><Target Name="Notes"><ReadLinesFromFile '
                                         'File="$(MSBuildThisFileDirectory)../docs/guide.md" /></Target></Project>'}

        # Act
        result = self.change_after(files)

        # Assert
        self.assertEqual("full", result["scope"])

    def test_source_text_naming_a_declared_document_does_not_overrule_the_policy(self):
        # Arrange
        files = {"tests/Docs/ReadmeTests.cs": 'var text = File.ReadAllText(Path.Combine(root, "docs", "guide.md"));',
                 "tests/Tests.csproj": '<Project><ItemGroup><Compile Update="Docs/Guide.*.cs" /></ItemGroup></Project>',
                 "eng/check.sh": "grep -q Guide docs/guide.md"}

        # Act
        result = self.change_after(files)

        # Assert
        self.assertEqual(("docs", []), (result["scope"], result["nonDocumentation"]))

class ContractGapTests(unittest.TestCase):
    def setUp(self):
        self.repository = Repository()
        self.addCleanup(self.repository.close)

    def change_after(self, files, changed="docs/guide.md"):
        for path, text in files.items():
            self.repository.write(path, text)

        self.repository.base = self.repository.commit()
        self.repository.write(changed, "changed")
        return self.repository.classify()

    def test_script_override_of_a_project_default_is_full(self):
        # Arrange
        files = {"build/Inputs.props": "<Project><PropertyGroup><DocInput>default.txt</DocInput></PropertyGroup>"
                                       '<ItemGroup><AdditionalFiles Include="$(DocInput)" /></ItemGroup></Project>',
                 "eng/build.sh": 'dotnet build -p:DocInput="$1"'}

        # Act
        result = self.change_after(files, "docs/reference/guide.md")

        # Assert
        self.assertEqual("full", result["scope"])

    def test_protected_file_under_a_documentation_path_stays_protected(self):
        # Arrange
        files = {"docs/check.py": 'text = open(root / "docs" / "guide.md").read()'}

        # Act
        result = self.change_after(files, "docs/check.py")

        # Assert
        self.assertEqual(("full", ["docs/check.py"]), (result["scope"], result["nonDocumentation"]))

    def test_project_directory_has_no_trailing_separator(self):
        # Arrange
        self.repository.write("src/Directory.Build.props", "<Project><ItemGroup>"
                              '<None Include="$(MSBuildProjectDirectory)Notice.md" /></ItemGroup></Project>')
        self.repository.commit()

        # Act
        inputs = scope.build_inputs(self.repository.root)

        # Assert
        self.assertEqual(({"src/CoreNotice.md"}, set()),
                         ({path for path in inputs["paths"] if "Notice" in path},
                          {path for path in inputs["paths"] if path == "src/Core/Notice.md"}))

    def test_symbolic_link_out_of_the_repository_is_full(self):
        # Arrange
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        (Path(outside.name) / "a.md").write_text("a", encoding="utf-8")
        (Path(outside.name) / "b.md").write_text("b", encoding="utf-8")
        link = self.repository.root / "docs" / "external.md"
        link.symlink_to(Path(outside.name) / "a.md")
        self.repository.base = self.repository.commit()
        link.unlink()
        link.symlink_to(Path(outside.name) / "b.md")

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual(("full", ["docs/external.md"]), (result["scope"], result["nonDocumentation"]))

    def test_removed_symbolic_link_is_full(self):
        # Arrange
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        target = Path(outside.name) / "target.md"
        target.write_text("target", encoding="utf-8")
        link = self.repository.root / "docs" / "external.md"
        link.symlink_to(target)
        self.repository.base = self.repository.commit()
        link.unlink()

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual(("full", ["docs/external.md"]), (result["scope"], result["nonDocumentation"]))

    def test_task_input_directory_can_also_contain_a_project(self):
        # Arrange
        self.repository.write("src/Core/Core.csproj", '<Project><PropertyGroup>'
                              '<InputRoot>$(MSBuildProjectDirectory)/..</InputRoot>'
                              '</PropertyGroup><Target Name="Check">'
                              '<Exec Command="python3 scan.py $(InputRoot)" />'
                              '</Target></Project>')
        self.repository.write("src/manual/guide.md", "Guide")
        self.repository.base = self.repository.commit()
        self.repository.write("src/manual/guide.md", "Changed guide")

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual(("full", ["src/manual/guide.md"]), (result["scope"], result["nonDocumentation"]))


class RepositoryRootPropertyTests(unittest.TestCase):
    """A property that names the repository root, as the package consumers of NestedSet use it."""

    ROOT = ("<PropertyGroup><RepositoryRoot Condition=\"'$(RepositoryRoot)' == ''\">"
            "$(MSBuildThisFileDirectory)../../..</RepositoryRoot></PropertyGroup>")

    def setUp(self):
        self.repository = Repository()
        self.addCleanup(self.repository.close)

    def change_after(self, body, changed="docs/guide.md"):
        self.repository.write("eng/consumer/App/App.csproj",
                              f'<Project Sdk="Microsoft.NET.Sdk">{self.ROOT}{body}</Project>')
        self.repository.write("docs/My Guide.md", "Guide")
        self.repository.base = self.repository.commit()
        self.repository.write(changed, "changed")
        return self.repository.classify()

    def test_root_used_only_in_source_paths_keeps_documents_documentation(self):
        # Arrange
        body = ('<ItemGroup><Compile Include="$(RepositoryRoot)/samples/**/*.cs" '
                'Exclude="$(RepositoryRoot)/samples/**/obj/**" /></ItemGroup>')

        # Act
        result = self.change_after(body)

        # Assert
        self.assertEqual("docs", result["scope"])

    def test_document_read_through_the_root_is_full(self):
        bodies = ('<ItemGroup><None Include="$(RepositoryRoot)/docs/My Guide.md" /></ItemGroup>',
                  '<Target Name="A"><Copy SourceFiles="$(RepositoryRoot)/docs/My Guide.md" /></Target>',
                  '<Target Name="A"><Copy SourceFiles="$(repositoryroot)\\docs\\My Guide.md" /></Target>',
                  '<Target Name="A"><Exec Command="cat &quot;$(RepositoryRoot)/docs/My Guide.md&quot;" /></Target>',
                  '<Target Name="A"><Exec Command="ls $(RepositoryRoot)/docs --all" /></Target>',
                  "<PropertyGroup><Guide>$(RepositoryRoot)/docs/My Guide.md</Guide></PropertyGroup>")
        for body in bodies:
            with self.subTest(body=body):
                # Arrange
                self.repository = Repository()
                self.addCleanup(self.repository.close)

                # Act
                result = self.change_after(body, "docs/My Guide.md")

                # Assert
                self.assertEqual("full", result["scope"])

    def test_root_handed_on_as_a_whole_is_full(self):
        bodies = ('<Target Name="A"><Exec Command="./run" WorkingDirectory="$(RepositoryRoot)" /></Target>',
                  "<PropertyGroup><Other>$(RepositoryRoot)</Other></PropertyGroup>",
                  "<PropertyGroup><Other>$(RepositoryRoot.Trim())/docs</Other></PropertyGroup>",
                  "<PropertyGroup><Other>$([System.IO.Path]::Combine($(RepositoryRoot), 'docs'))</Other>"
                  "</PropertyGroup>",
                  '<Target Name="A"><Copy SourceFiles="$(RepositoryRoot)/$(Folder)/guide.md" /></Target>')
        for body in bodies:
            with self.subTest(body=body):
                # Arrange
                self.repository = Repository()
                self.addCleanup(self.repository.close)
                used = '<ItemGroup><Compile Include="$(RepositoryRoot)/samples/A.cs" /></ItemGroup>'

                # Act
                result = self.change_after(used + body)

                # Assert
                self.assertEqual("full", result["scope"])

    def test_root_no_file_uses_is_full(self):
        # Arrange
        body = ""

        # Act
        result = self.change_after(body)

        # Assert
        self.assertEqual("full", result["scope"])

    def test_computed_condition_beside_a_known_root_use_keeps_the_build_input(self):
        # Arrange
        body = ('<ItemGroup><Compile Include="$(RepositoryRoot)/samples/A.cs" /></ItemGroup>'
                '<PropertyGroup><Folder>docs</Folder></PropertyGroup>'
                '<Target Name="Check" Condition="Exists(\'$(RepositoryRoot)/$(Folder)/guide.md\')" />')

        # Act
        result = self.change_after(body)

        # Assert
        self.assertEqual("full", result["scope"])


class DerivedItemTests(unittest.TestCase):
    """Item lists computed during the build, as the package validation of SafeMigrations uses them."""

    def setUp(self):
        self.repository = Repository()
        self.addCleanup(self.repository.close)

    def change_after(self, body):
        self.repository.write("Directory.Build.targets", f"<Project>{body}</Project>")
        self.repository.base = self.repository.commit()
        self.repository.write("docs/guide.md", "changed")
        return self.repository.classify()

    def test_transform_to_another_extension_keeps_documents_documentation(self):
        # Arrange
        body = "<ItemGroup><A Include=\"@(D->'$(NuGetPackageRoot)%(Folder)/%(Name).dll')\" /></ItemGroup>"

        # Act
        result = self.change_after(body)

        # Assert
        self.assertEqual("docs", result["scope"])

    def test_transform_that_can_name_a_document_is_full(self):
        for expression in ("%(Folder)/%(Name).md", "%(Folder)/%(Name)", "docs/guide%(Extension)"):
            with self.subTest(expression=expression):
                # Arrange
                body = f"<ItemGroup><A Include=\"@(D->'{expression}')\" /></ItemGroup>"

                # Act
                result = self.change_after(body)

                # Assert
                self.assertEqual("full", result["scope"])

    def test_property_listing_task_outputs_keeps_documents_documentation(self):
        # Arrange
        body = ("<PropertyGroup><Paths>@(R->'%(ReferencePath)', ',')</Paths>"
                "<Paths>$([MSBuild]::Unescape($(Paths.Replace(',', ';'))))</Paths></PropertyGroup>"
                '<ItemGroup><A Include="$(Paths)" /></ItemGroup>')

        # Act
        result = self.change_after(body)

        # Assert
        self.assertEqual("docs", result["scope"])

    def test_property_listing_computed_metadata_is_full(self):
        # Arrange
        body = ('<ItemGroup><R Include="a"><ReferencePath>$(Folder)/guide.md</ReferencePath></R></ItemGroup>'
                "<PropertyGroup><Paths>@(R->'%(ReferencePath)')</Paths></PropertyGroup>"
                '<ItemGroup><A Include="$(Paths)" /></ItemGroup>')

        # Act
        result = self.change_after(body)

        # Assert
        self.assertEqual("full", result["scope"])

    def test_filename_metadata_can_turn_a_text_file_into_a_markdown_input(self):
        # Arrange
        self.repository.write("src/Core/guide.md.txt", "source")
        body = ('<ItemGroup><Source Include="guide.md.txt" /></ItemGroup><Target Name="Check">'
                "<PropertyGroup><Names>@(Source->'%(Filename)')</Names></PropertyGroup>"
                '<ItemGroup><Read Include="../../docs/$(Names)" /></ItemGroup>'
                '<ReadLinesFromFile File="@(Read)" /></Target>')

        # Act
        result = self.change_after(body)

        # Assert
        self.assertEqual("full", result["scope"])

    def test_item_list_used_under_another_directory_can_read_another_file(self):
        # Arrange
        self.repository.write("src/Core/guide.md", "source")
        body = ('<ItemGroup><Source Include="guide.md" /></ItemGroup><Target Name="Check">'
                '<PropertyGroup><Names>@(Source)</Names></PropertyGroup>'
                '<ItemGroup><Read Include="../../docs/$(Names)" /></ItemGroup>'
                '<ReadLinesFromFile File="@(Read)" /></Target>')

        # Act
        result = self.change_after(body)

        # Assert
        self.assertEqual("full", result["scope"])

    def test_replacing_punctuation_can_change_a_file_extension(self):
        # Arrange
        body = ("<PropertyGroup><Paths>../../docs/guide-md</Paths>"
                "<Paths>$(Paths.Replace('-', '.'))</Paths></PropertyGroup>"
                '<ItemGroup><Read Include="$(Paths)" /></ItemGroup>')

        # Act
        result = self.change_after(body)

        # Assert
        self.assertEqual("full", result["scope"])

    def test_property_that_replaces_text_is_full(self):
        # Arrange
        body = ("<PropertyGroup><Paths>@(R)</Paths><Paths>$(Paths.Replace('x', 'docs/guide.md'))</Paths>"
                '</PropertyGroup><ItemGroup><A Include="$(Paths)" /></ItemGroup>')

        # Act
        result = self.change_after(body)

        # Assert
        self.assertEqual("full", result["scope"])


class EmbeddedPathTests(unittest.TestCase):
    def setUp(self):
        self.repository = Repository({"schemaVersion": 1, "documentation": ["docs/**", "assets/**"]})
        self.addCleanup(self.repository.close)

    def prepare_change(self, body, path):
        self.repository.write("src/Core/Core.csproj", '<Project><ItemGroup>'
                              '<None Include="../../assets/icon.png" Pack="true" PackagePath="/" />'
                              f'</ItemGroup><Target Name="Read">{body}</Target></Project>')
        self.repository.write(path, "before")
        self.repository.base = self.repository.commit()
        self.repository.write(path, "after")

    def test_command_function_and_transform_protect_documents_and_packed_images(self):
        for path in ("docs/guide.md", "assets/icon.png"):
            directory, name = path.split("/")
            stem, extension = name.split(".")
            bodies = (f'<Exec Command="cat ../../{path}" />',
                      f"<PropertyGroup><Text>$([System.IO.File]::ReadAllText('../../{path}'))</Text></PropertyGroup>",
                      f'<ItemGroup><D Include="one"><N>{stem}</N></D></ItemGroup>'
                      f'<Copy SourceFiles="@(D-&gt;\'../../{directory}/%(N).{extension}\')" DestinationFolder="out" />')
            for body in bodies:
                with self.subTest(path=path, body=body):
                    # Arrange
                    self.prepare_change(body, path)

                    # Act
                    result = self.repository.classify()

                    # Assert
                    self.assertEqual(("full", [path]), (result["scope"], result["nonDocumentation"]))

    def test_embedded_argument_preserves_spaces_and_path_boundaries(self):
        for body in ('<Exec Command="cat &quot;../../docs/My Guide.md&quot;|wc -l" />',
                     '<Exec Command="check --file=\'../../docs/My Guide.md\' --verify" />',
                     "<PropertyGroup><Text>$([System.IO.File]::ReadAllText('../../docs/My%20Guide.md'))"
                     "</Text></PropertyGroup>"):
            with self.subTest(body=body):
                # Arrange
                self.prepare_change(body, "docs/My Guide.md")

                # Act
                result = self.repository.classify()

                # Assert
                self.assertEqual("full", result["scope"])

    def test_computed_task_paths_protect_documents_and_packed_images(self):
        for path in ("docs/guide.md", "assets/icon.png"):
            with self.subTest(path=path):
                # Arrange
                directory, filename = path.split("/")
                body = (f"<PropertyGroup><InputName>{filename}</InputName></PropertyGroup>"
                        f'<GetFileHash Files="../../{directory}/$(InputName)" />')
                self.prepare_change(body, path)

                # Act
                result = self.repository.classify()

                # Assert
                self.assertEqual("full", result["scope"])

    def test_exec_decodes_a_literal_percent_once(self):
        # Arrange
        self.prepare_change('<Exec Command="cat %22../../docs/a%2520b.md%22" />', "docs/a%20b.md")
        changed = self.repository.commit()
        self.repository.write("docs/a b.md", "different file")
        sibling = self.repository.commit()

        # Act
        literal = scope.classify(self.repository.root, self.repository.base, changed)
        space = scope.classify(self.repository.root, changed, sibling)

        # Assert
        self.assertEqual(("full", "docs"), (literal["scope"], space["scope"]))

    def test_unquoted_file_argument_and_equals_in_a_file_name(self):
        cases = (("<PropertyGroup><Text>$([System.IO.File]::ReadAllText(../../docs/guide.md))</Text>"
                  "</PropertyGroup>", "docs/guide.md"),
                 ('<Exec Command="cat ../../docs/a=b.md" />', "docs/a=b.md"))
        for body, path in cases:
            with self.subTest(path=path):
                # Arrange
                self.prepare_change(body, path)

                # Act
                result = self.repository.classify()

                # Assert
                self.assertEqual("full", result["scope"])

    def test_unrelated_embedded_paths_do_not_protect_every_document(self):
        for body in ('<Exec Command="cat ../../other/guide.md" />',
                     "<PropertyGroup><Text>$([System.IO.File]::ReadAllText('../../other/guide.md'))"
                     "</Text></PropertyGroup>",
                     '<Copy SourceFiles="@(D-&gt;\'../../other/%(N).md\')" DestinationFolder="out" />',
                     '<GetFileHash Files="@(Runtime-&gt;\'$(OutDir)%(Filename)%(Extension)\')" />'):
            with self.subTest(body=body):
                # Arrange
                self.prepare_change(body, "docs/guide.md")

                # Act
                result = self.repository.classify()

                # Assert
                self.assertEqual("docs", result["scope"])

    def test_import_search_starting_at_the_root_does_not_read_every_document(self):
        # Arrange
        self.repository.write("src/Directory.Build.props", """<Project>
            <Import Project="$([MSBuild]::GetPathOfFileAbove('Directory.Build.props',
                             '$(MSBuildThisFileDirectory)../'))" />
        </Project>""")
        self.prepare_change("", "docs/guide.md")

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual("docs", result["scope"])


class PackedImageTests(unittest.TestCase):
    ICON = ('<Project Sdk="Microsoft.NET.Sdk"><ItemGroup><None Pack="true" PackagePath="/" '
            'Include="$(MSBuildThisFileDirectory)../assets/$(MSBuildProjectName)/icon-128.png" />'
            "</ItemGroup></Project>")

    def setUp(self):
        self.repository = Repository({"schemaVersion": 1, "documentation": ["docs/**", "assets/**"]})
        self.addCleanup(self.repository.close)
        self.repository.write("src/Directory.Build.props", self.ICON)
        self.repository.write("assets/Core/icon-128.png", "old pixels")
        self.repository.write("assets/Core/icon.svg", "<svg />")
        self.repository.base = self.repository.commit()

    def test_new_content_of_a_packed_image_is_docs(self):
        # Arrange
        self.repository.write("assets/Core/icon-128.png", "new pixels")
        self.repository.write("assets/Core/icon.svg", "<svg></svg>")

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual("docs", result["scope"])

    def test_added_packed_image_is_full(self):
        # Arrange
        self.repository.write("assets/Other/icon-128.png", "pixels")

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual("full", result["scope"])

    def test_image_read_by_a_task_is_full_even_when_it_is_also_packed(self):
        # Arrange
        self.repository.write("src/Core/Core.csproj", '<Project><ItemGroup>'
                              '<None Include="../../assets/Core/icon.svg" Pack="true" PackagePath="/" />'
                              '</ItemGroup><Target Name="Check">'
                              '<XmlPeek XmlInputPath="../../assets/Core/icon.svg" Query="/svg/title/text()" />'
                              '</Target></Project>')
        self.repository.base = self.repository.commit()
        self.repository.write("assets/Core/icon.svg", "<svg><title>Changed</title></svg>")

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual(("full", ["assets/Core/icon.svg"]), (result["scope"], result["nonDocumentation"]))

    def test_other_uses_of_a_packed_image_still_require_the_full_check(self):
        for item in ('<EmbeddedResource Include="../../assets/**/*.png" />',
                     '<None Include="../../assets/Core/icon-128.png" CopyToOutputDirectory="Always" Pack="true" />',
                     '<AdditionalFiles Include="../../assets/Core/icon-128.png" />'):
            with self.subTest(item=item):
                # Arrange
                self.repository.write("src/Core/Core.csproj", f"<Project><ItemGroup>{item}</ItemGroup></Project>")
                self.repository.base = self.repository.commit()
                self.repository.write("assets/Core/icon-128.png", item)

                # Act
                result = self.repository.classify()

                # Assert
                self.assertEqual("full", result["scope"])

    def test_task_reading_a_packed_icon_indirectly_is_full(self):
        for source in ("@(None)", "../../assets/$(MSBuildProjectName)/icon-128.png"):
            with self.subTest(source=source):
                # Arrange
                self.repository.write("src/Core/Core.csproj", '<Project><Target Name="Check">'
                                      f'<GetFileHash Files="{source}" /></Target></Project>')
                self.repository.base = self.repository.commit()
                self.repository.write("assets/Core/icon-128.png", source)

                # Act
                result = self.repository.classify()

                # Assert
                self.assertEqual("full", result["scope"])

    def test_task_reading_a_packed_icon_through_a_computed_property_is_full(self):
        # Arrange
        self.repository.write("src/Core/Core.csproj", '<Project><PropertyGroup>'
                              '<Icon>../../assets/$(MSBuildProjectName)/icon-128.png</Icon>'
                              '</PropertyGroup><Target Name="Check"><GetFileHash Files="$(Icon)" />'
                              '</Target></Project>')
        self.repository.base = self.repository.commit()
        self.repository.write("assets/Core/icon-128.png", "changed pixels")

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual("full", result["scope"])

    def test_modifying_one_icon_cannot_hide_a_removed_icon_in_the_same_change(self):
        # Arrange
        self.repository.write("assets/Other/icon-128.png", "old pixels")
        self.repository.base = self.repository.commit()
        self.repository.write("assets/Other/icon-128.png", "new pixels")
        (self.repository.root / "assets/Core/icon-128.png").unlink()

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual(("full", ["assets/Core/icon-128.png"]), (result["scope"], result["nonDocumentation"]))

    def test_removed_packed_image_is_full(self):
        # Arrange
        (self.repository.root / "assets/Core/icon-128.png").unlink()

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual("full", result["scope"])

    def test_image_the_policy_does_not_list_is_full(self):
        # Arrange
        repository = Repository()
        self.addCleanup(repository.close)
        repository.write("assets/Core/icon-128.png", "old")
        repository.base = repository.commit()
        repository.write("assets/Core/icon-128.png", "new")

        # Act
        result = repository.classify()

        # Assert
        self.assertEqual("full", result["scope"])

    def test_new_content_of_a_packed_document_is_full(self):
        # Arrange
        self.repository.write("src/Core/Core.csproj", PROJECT.replace("README.md", "docs\\guide.md"))
        self.repository.base = self.repository.commit()
        self.repository.write("docs/guide.md", "changed")

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual("full", result["scope"])


class DecisionIndexTests(unittest.TestCase):
    ENTRY = {"id": "D-001", "title": "First", "status": "accepted", "date": "2026-12-06", "path": "D-001-first.md",
             "supersedes": [], "superseded_by": None, "amends": [], "amended_by": [], "depends_on": []}
    INDEX = {"schema_version": 1, "decisions": [ENTRY]}

    def setUp(self):
        self.repository = Repository()
        self.addCleanup(self.repository.close)
        self.repository.write("docs/decisions/D-001-first.md", "# D-001")

    def change_after(self, index, changed=("docs/decisions/D-001-first.md", "docs/decisions/index.json"),
                     path="docs/decisions/index.json"):
        self.repository.write(path, index if isinstance(index, str) else json.dumps(index))
        self.repository.base = self.repository.commit()
        for name in changed:
            self.repository.write(name, (self.repository.root / name).read_text(encoding="utf-8") + "\n")

        return self.repository.classify()

    def test_record_and_its_generated_index_are_documentation(self):
        # Act
        result = self.change_after(self.INDEX)

        # Assert
        self.assertEqual(("docs", []), (result["scope"], result["nonDocumentation"]))

    def test_record_listed_in_the_index_alone_is_documentation(self):
        # Act
        result = self.change_after(self.INDEX, changed=("docs/decisions/D-001-first.md",))

        # Assert
        self.assertEqual("docs", result["scope"])

    def test_json_with_another_field_stays_protected(self):
        # Act
        result = self.change_after({**self.INDEX, "settings": {}})

        # Assert
        self.assertEqual(("full", ["docs/decisions/index.json"]), (result["scope"], result["nonDocumentation"]))

    def test_index_naming_a_file_outside_its_directory_stays_protected(self):
        # Arrange
        index = {"schema_version": 1, "decisions": [{"id": "D-001", "path": "../../src/Core/Code.cs"}]}

        # Act
        result = self.change_after(index, changed=("docs/decisions/index.json",))

        # Assert
        self.assertEqual(("full", ["docs/decisions/index.json"]), (result["scope"], result["nonDocumentation"]))

    def test_invalid_json_stays_protected(self):
        # Act
        result = self.change_after("{", changed=("docs/decisions/index.json",))

        # Assert
        self.assertEqual("full", result["scope"])

    def test_json_of_another_name_stays_protected(self):
        # Act
        result = self.change_after(self.INDEX, changed=("docs/decisions/records.json",),
                                   path="docs/decisions/records.json")

        # Assert
        self.assertEqual(("full", ["docs/decisions/records.json"]), (result["scope"], result["nonDocumentation"]))

    def test_index_outside_the_documentation_paths_stays_protected(self):
        # Act
        result = self.change_after(self.INDEX, changed=("data/index.json",), path="data/index.json")

        # Assert
        self.assertEqual(("full", ["data/index.json"]), (result["scope"], result["nonDocumentation"]))

    def test_index_below_a_protected_directory_stays_protected(self):
        # Arrange
        self.repository.write(".github/change-scope.json", json.dumps(
            {"schemaVersion": 1, "documentation": ["**"]}))
        self.repository.write(".github/D-001-first.md", "# D-001")

        # Act
        result = self.change_after(self.INDEX, changed=(".github/index.json",), path=".github/index.json")

        # Assert
        self.assertEqual(("full", [".github/index.json"]), (result["scope"], result["nonDocumentation"]))

    def test_index_that_does_not_have_the_documented_form_stays_protected(self):
        # Arrange
        cases = {
            "unknown schema version": {"schema_version": 2, "decisions": [self.ENTRY]},
            "boolean schema version": {"schema_version": True, "decisions": [self.ENTRY]},
            "record that is not tracked": {"schema_version": 1, "decisions": [{**self.ENTRY, "path": "D-002.md"}]},
            "record that is not Markdown": {"schema_version": 1, "decisions": [{**self.ENTRY, "path": "notes.txt"}]},
            "entry with an unknown key": {"schema_version": 1, "decisions": [{**self.ENTRY, "command": "run"}]},
            "entry without a key": {"schema_version": 1, "decisions": [{"id": "D-001", "path": "D-001-first.md"}]},
            "entry with a wrong type": {"schema_version": 1, "decisions": [{**self.ENTRY, "amends": "D-000"}]},
            "decisions that are no list": {"schema_version": 1, "decisions": {"D-001": self.ENTRY}},
        }
        self.repository.write("docs/decisions/notes.txt", "notes")

        for name, index in cases.items():
            with self.subTest(name):
                # Act
                result = self.change_after(index, changed=("docs/decisions/index.json",))

                # Assert
                self.assertEqual(("full", ["docs/decisions/index.json"]),
                                 (result["scope"], result["nonDocumentation"]))

    def test_deleted_index_is_full(self):
        # Arrange
        self.repository.write("docs/decisions/index.json", json.dumps(self.INDEX))
        self.repository.base = self.repository.commit()
        (self.repository.root / "docs/decisions/index.json").unlink()

        # Act
        result = self.repository.classify()

        # Assert
        self.assertEqual(("full", ["docs/decisions/index.json"]), (result["scope"], result["nonDocumentation"]))


class GlobRegexTests(unittest.TestCase):
    def test_translation_matches_full_match(self):
        # Arrange
        patterns = ["docs/**", "**/*.md", "*.md", "docs/**/*.md", "src/Core/*.cs", "a?c/**", "docs/**/x/*.txt"]
        paths = ["docs", "docs/a.md", "docs/a/b.md", "README.md", "src/README.md", "src/Core/A.cs", "src/Core/x/A.cs",
                 "abc/d", "docs/x/y.txt", "docs/q/x/y.txt", "docs/x/z/y.txt"]

        # Act
        mismatches = [(pattern, path) for pattern in patterns for path in paths
                      if bool(re.fullmatch(scope.glob_regex(pattern), path))
                      != PurePosixPath(path).full_match(pattern)]

        # Assert
        self.assertEqual([], mismatches)


class JudgeTests(unittest.TestCase):
    def test_scopes_allow_only_their_own_skips(self):
        # Arrange
        expected = {"docs": {"python", "mysql"}, "reduced": {"mysql"}, "full": set()}

        for change, allowed in expected.items():
            for job in ("python", "mysql", "architecture"):
                for result in ("success", "skipped", "failure", "cancelled", "unknown", None):
                    with self.subTest(change=change, job=job, result=result):
                        # Arrange
                        results = {name: {"result": "success"} for name in ("python", "mysql", "architecture")}
                        results[job]["result"] = result

                        # Act
                        problems = scope.judge(results, change, ["python", "mysql"], ["mysql"])

                        # Assert
                        passed = result == "success" or (result == "skipped" and job in allowed)
                        self.assertEqual([] if passed else [f"{job} ended with {result}."], problems)

    def test_reduced_may_not_exempt_a_job_required_for_docs_even_if_it_passed(self):
        # Arrange
        results = {"architecture": {"result": "success"}}

        # Act
        problems = scope.judge(results, "full", [], ["architecture"])

        # Assert
        self.assertEqual(["Reduced skips must be skippable for docs too: architecture."], problems)

    def test_documentation_change_may_skip_listed_jobs(self):
        # Arrange
        results = {"scope": {"result": "success"}, "tests": {"result": "skipped"}}

        # Act
        problems = scope.judge(results, "docs", ["tests"])

        # Assert
        self.assertEqual([], problems)

    def test_full_change_may_skip_nothing(self):
        # Arrange
        results = {"scope": {"result": "success"}, "tests": {"result": "skipped"}}

        # Act
        problems = scope.judge(results, "full", ["tests"])

        # Assert
        self.assertEqual(["tests ended with skipped."], problems)

    def test_unlisted_skipped_job_fails_for_documentation(self):
        # Arrange
        results = {"scope": {"result": "success"}, "docs-checks": {"result": "skipped"}}

        # Act
        problems = scope.judge(results, "docs", [])

        # Assert
        self.assertEqual(["docs-checks ended with skipped."], problems)

    def test_failure_fails_in_every_scope(self):
        # Arrange
        results = {"scope": {"result": "success"}, "tests": {"result": "failure"}}

        # Act
        problems = scope.judge(results, "docs", ["tests"])

        # Assert
        self.assertEqual(["tests ended with failure."], problems)

    def test_skippable_name_without_job_fails(self):
        # Arrange
        results = {"scope": {"result": "success"}}

        # Act
        problems = scope.judge(results, "docs", ["test"])

        # Assert
        self.assertEqual(["Skippable jobs are not needed by the gate: test."], problems)


class GateCommandTests(unittest.TestCase):
    def run_gate(self, results, scope_name, skippable, reduced=None):
        from unittest import mock

        from tools.change_scope import __main__ as cli

        environment = {"GATE_RESULTS": json.dumps(results), "GATE_SKIPPABLE": json.dumps(skippable)}
        if reduced is not None:
            environment["GATE_REDUCED_SKIPPABLE"] = reduced

        with mock.patch.dict(os.environ, environment, clear=True):
            return cli.main(["gate", "--scope", scope_name])

    def test_reduced_skips_require_explicit_permission(self):
        # Arrange
        import contextlib
        import io

        results = {"scope": {"result": "success"}, "python": {"result": "success"}, "mysql": {"result": "skipped"}}
        skippable = ["python", "mysql"]
        errors = io.StringIO()

        # Act
        with contextlib.redirect_stderr(errors):
            absent = self.run_gate(results, "reduced", skippable)
            allowed = self.run_gate(results, "reduced", skippable, '["mysql"]')
            forbidden = self.run_gate(results, "full", skippable, '["mysql"]')

        # Assert
        self.assertEqual((1, 0, 1), (absent, allowed, forbidden))
        self.assertEqual("::error::mysql ended with skipped.\n" * 2, errors.getvalue())

    def test_invalid_reduced_list_fails_even_when_no_job_skipped(self):
        import contextlib
        import io

        for value in ("[", "null", "{}", '"mysql"', "[false]", "[[]]", '[""]'):
            with self.subTest(value=value):
                # Arrange
                results = {"mysql": {"result": "success"}}
                errors = io.StringIO()

                # Act
                with contextlib.redirect_stderr(errors):
                    code = self.run_gate(results, "docs", ["mysql"], value)

                # Assert
                self.assertEqual(1, code)
                self.assertIn("GATE_REDUCED_SKIPPABLE", errors.getvalue())

    def test_documentation_change_with_skipped_tests_passes(self):
        # Arrange
        results = {"scope": {"result": "success"}, "tests": {"result": "skipped"}}

        # Act
        code = self.run_gate(results, "docs", ["tests"])

        # Assert
        self.assertEqual(0, code)

    def test_missing_scope_output_fails(self):
        # Arrange
        import contextlib
        import io

        results = {"scope": {"result": "failure"}, "tests": {"result": "skipped"}}
        errors = io.StringIO()

        # Act
        with contextlib.redirect_stderr(errors):
            code = self.run_gate(results, "", ["tests"])

        # Assert
        self.assertEqual(
            (1, "::error::Unknown scope ''. scope ended with failure. tests ended with skipped.\n"),
            (code, errors.getvalue()))

    def test_classify_without_base_is_full(self):
        # Arrange
        from unittest import mock

        from tools.change_scope import __main__ as cli

        output = Path(tempfile.mkdtemp()) / "output"

        # Act
        with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=True):
            code = cli.main(["classify", "--root", ".", "--base", ""])

        # Assert
        self.assertEqual((0, "scope=full\n"), (code, output.read_text(encoding="ascii")))
