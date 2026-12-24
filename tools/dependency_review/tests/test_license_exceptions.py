import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from tools.dependency_review import license_exceptions as check

APPROVED = "pkg:nuget/Microsoft.Data.SqlClient.SNI.runtime@6.0.3"


def added(name, version, purl=None, ecosystem="nuget"):
    return {"change_type": "added", "name": name, "version": version, "ecosystem": ecosystem,
            "package_url": purl if purl is not None else f"pkg:nuget/{name}@{version}"}


def added_python(name, version, purl=None):
    return added(name, version, purl if purl is not None else f"pkg:pypi/{name}@{version}", ecosystem="pip")


class ParseExceptionsTests(unittest.TestCase):
    def test_invalid_names_fail_even_without_a_dependency_change(self):
        # Arrange
        names = ("pypi/-wrong-", "pypi/bad name", "pypi/a$b", "pypi/a-", "pypi/\u00e4",
                 "nuget/bad name", "nuget/-wrong", "nuget/A..B", "nuget/" + "a" * 101)

        for name in names:
            with self.subTest(name=name):
                # Act
                with self.assertRaises(check.LicenseExceptionError) as raised:
                    check.parse_exceptions(f"pkg:{name}@1.2.3")

                # Assert
                self.assertIn("package name", str(raised.exception))

    def test_invalid_versions_fail_even_without_a_dependency_change(self):
        # Arrange
        versions = ("*", "1.*", ">=1", "~=1.2", "[1.0]", "latest", "1 2", "1..2", "1.0+", "%2A")

        for package in ("pypi/lark", "nuget/SQLite"):
            for version in versions:
                with self.subTest(package=package, version=version):
                    # Act
                    with self.assertRaises(check.LicenseExceptionError) as raised:
                        check.parse_exceptions(f"pkg:{package}@{version}")

                    # Assert
                    self.assertIn("exact version", str(raised.exception))

    def test_invalid_nuget_components_fail(self):
        # Arrange
        versions = ("1.2.3.4.5", "1.2147483648.0", "1.2.3-preview.01")

        for version in versions:
            with self.subTest(version=version):
                # Act
                with self.assertRaises(check.LicenseExceptionError) as raised:
                    check.parse_exceptions(f"pkg:nuget/SQLite@{version}")

                # Assert
                self.assertIn("exact version", str(raised.exception))

    def test_valid_versions_keep_their_exact_spelling(self):
        # Arrange
        cases = (("pypi", "a", "1"), ("pypi", "test-2", "1!2.0rc1.post2.dev3+linux.1"),
                 ("pypi", "lark", "v1.0-beta.2"), ("nuget", "A_B", "1.2.3.4"),
                 ("nuget", "Lib.Core", "2.0.0-preview.1+build.5"),
                 ("nuget", "a" * 100, "2147483647.0.0-0+01"))

        for kind, name, version in cases:
            with self.subTest(kind=kind, name=name, version=version):
                # Act
                approved = check.parse_exceptions(f"pkg:{kind}/{name}@{version}")

                # Assert
                self.assertEqual({(kind, name.lower()): version}, approved)

    def test_entries_are_keyed_by_lower_case_name(self):
        # Arrange
        text = f"{APPROVED}, pkg:nuget/Microsoft.Identity.Client.NativeInterop@0.20.6"

        # Act
        approved = check.parse_exceptions(text)

        # Assert
        self.assertEqual({("nuget", "microsoft.data.sqlclient.sni.runtime"): "6.0.3",
                          ("nuget", "microsoft.identity.client.nativeinterop"): "0.20.6"}, approved)

    def test_entry_without_version_fails(self):
        # Arrange
        text = "pkg:nuget/Microsoft.Data.SqlClient.SNI.runtime"

        # Act
        with self.assertRaises(check.LicenseExceptionError) as raised:
            check.parse_exceptions(text)

        # Assert
        self.assertIn("pkg:nuget/Name@version", str(raised.exception))

    def test_same_name_of_both_types_keeps_both_versions(self):
        # Arrange
        text = "pkg:nuget/Lark@2.0.0, pkg:pypi/lark@1.3.1"

        # Act
        approved = check.parse_exceptions(text)

        # Assert
        self.assertEqual({("nuget", "lark"): "2.0.0", ("pypi", "lark"): "1.3.1"}, approved)

    def test_repeated_entry_is_accepted(self):
        # Arrange
        text = "pkg:pypi/lark@1.3.1, pkg:pypi/lark@1.3.1"

        # Act
        approved = check.parse_exceptions(text)

        # Assert
        self.assertEqual({("pypi", "lark"): "1.3.1"}, approved)

    def test_two_versions_of_one_package_fail(self):
        # Arrange
        text = "pkg:nuget/SQLite@3.53.4, pkg:nuget/sqlite@3.53.5"

        # Act
        with self.assertRaises(check.LicenseExceptionError) as raised:
            check.parse_exceptions(text)

        # Assert
        self.assertIn("more than one version", str(raised.exception))

    def test_python_entry_without_version_fails(self):
        # Arrange
        text = "pkg:pypi/lark"

        # Act
        with self.assertRaises(check.LicenseExceptionError) as raised:
            check.parse_exceptions(text)

        # Assert
        self.assertIn("pkg:pypi/name@version", str(raised.exception))

    def test_unknown_package_type_fails(self):
        # Arrange
        text = "pkg:npm/left-pad@1.3.0"

        # Act
        with self.assertRaises(check.LicenseExceptionError) as raised:
            check.parse_exceptions(text)

        # Assert
        self.assertIn("pkg:pypi/name@version", str(raised.exception))

    def test_percent_encoded_name_fails(self):
        # Arrange
        text = "pkg:pypi/l%61rk@1.3.1"

        # Act
        with self.assertRaises(check.LicenseExceptionError) as raised:
            check.parse_exceptions(text)

        # Assert
        self.assertIn("pkg:pypi/name@version", str(raised.exception))

    def test_empty_entry_fails(self):
        # Arrange
        text = "pkg:pypi/lark@1.3.1,"

        # Act
        with self.assertRaises(check.LicenseExceptionError) as raised:
            check.parse_exceptions(text)

        # Assert
        self.assertIn("pkg:pypi/name@version", str(raised.exception))

    def test_python_name_that_is_not_normalized_fails(self):
        # Arrange
        names = ("typing_extensions", "typing.extensions", "Typing-Extensions", "typing--extensions")

        for name in names:
            with self.subTest(name=name):
                # Act
                with self.assertRaises(check.LicenseExceptionError) as raised:
                    check.parse_exceptions(f"pkg:pypi/{name}@4.16.0")

                # Assert
                self.assertIn("normalized name pkg:pypi/typing-extensions:", str(raised.exception))


class CheckChangesTests(unittest.TestCase):
    def setUp(self):
        self.approved = check.parse_exceptions(APPROVED)

    def test_exact_reviewed_version_passes(self):
        # Arrange
        changes = [added("Microsoft.Data.SqlClient.SNI.runtime", "6.0.3")]

        # Act
        result = check.check_changes(changes, self.approved)

        # Assert
        self.assertIsNone(result)

    def test_other_version_fails(self):
        # Arrange
        changes = [added("Microsoft.Data.SqlClient.SNI.runtime", "6.0.4")]

        # Act
        with self.assertRaises(check.LicenseExceptionError) as raised:
            check.check_changes(changes, self.approved)

        # Assert
        self.assertIn("6.0.3", str(raised.exception))

    def test_name_in_other_case_with_other_version_fails(self):
        # Arrange
        changes = [added("microsoft.data.sqlclient.sni.runtime", "7.0.0")]

        # Act
        with self.assertRaises(check.LicenseExceptionError) as raised:
            check.check_changes(changes, self.approved)

        # Assert
        self.assertIn("microsoft.data.sqlclient.sni.runtime 6.0.3", str(raised.exception))

    def test_mismatching_package_url_fails(self):
        # Arrange
        changes = [added("Microsoft.Data.SqlClient.SNI.runtime", "6.0.3",
                         purl="pkg:nuget/Microsoft.Data.SqlClient.SNI.runtime@6.0.4")]

        # Act
        with self.assertRaises(check.LicenseExceptionError) as raised:
            check.check_changes(changes, self.approved)

        # Assert
        self.assertIn("microsoft.data.sqlclient.sni.runtime 6.0.3", str(raised.exception))

    def test_package_matched_only_through_package_url_fails(self):
        # Arrange
        changes = [added("Other", "6.0.3", purl="pkg:nuget/Microsoft.Data.SqlClient.SNI.runtime@6.0.3")]

        # Act
        with self.assertRaises(check.LicenseExceptionError) as raised:
            check.check_changes(changes, self.approved)

        # Assert
        self.assertIn("microsoft.data.sqlclient.sni.runtime 6.0.3", str(raised.exception))

    def test_removed_and_unrelated_packages_are_ignored(self):
        # Arrange
        removed = added("Microsoft.Data.SqlClient.SNI.runtime", "5.0.0")
        removed["change_type"] = "removed"
        changes = [removed, added("Serilog", "4.0.0")]

        # Act
        result = check.check_changes(changes, self.approved)

        # Assert
        self.assertIsNone(result)

    def test_unknown_change_type_fails(self):
        # Arrange
        changes = [{"change_type": "updated"}]

        # Act
        with self.assertRaises(check.LicenseExceptionError) as raised:
            check.check_changes(changes, self.approved)

        # Assert
        self.assertIn("Invalid", str(raised.exception))

    def test_non_array_comparison_fails(self):
        # Arrange
        changes = {"change_type": "added"}

        # Act
        with self.assertRaises(check.LicenseExceptionError) as raised:
            check.check_changes(changes, self.approved)

        # Assert
        self.assertIn("array", str(raised.exception))


class CheckPythonChangesTests(unittest.TestCase):
    def setUp(self):
        self.approved = check.parse_exceptions(f"{APPROVED}, pkg:pypi/typing-extensions@4.16.0")

    def test_exact_reviewed_version_passes(self):
        # Arrange
        changes = [added_python("typing-extensions", "4.16.0")]

        # Act
        result = check.check_changes(changes, self.approved)

        # Assert
        self.assertIsNone(result)

    def test_other_version_fails(self):
        # Arrange
        changes = [added_python("typing-extensions", "4.17.0")]

        # Act
        with self.assertRaises(check.LicenseExceptionError) as raised:
            check.check_changes(changes, self.approved)

        # Assert
        self.assertIn("PyPI typing-extensions 4.16.0", str(raised.exception))

    def test_nuget_package_of_the_same_name_is_not_covered(self):
        # Arrange
        changes = [added("typing-extensions", "9.9.9")]

        # Act
        result = check.check_changes(changes, self.approved)

        # Assert
        self.assertIsNone(result)

    def test_python_package_with_the_name_of_a_nuget_exception_is_not_covered(self):
        # Arrange
        changes = [added_python("microsoft.data.sqlclient.sni.runtime", "9.9.9")]

        # Act
        result = check.check_changes(changes, self.approved)

        # Assert
        self.assertIsNone(result)

    def test_nuget_package_url_of_a_python_package_fails(self):
        # Arrange
        changes = [added("typing-extensions", "4.16.0", ecosystem="pip")]

        # Act
        with self.assertRaises(check.LicenseExceptionError) as raised:
            check.check_changes(changes, self.approved)

        # Assert
        self.assertIn("PyPI typing-extensions 4.16.0", str(raised.exception))

    def test_python_package_url_of_a_nuget_package_fails(self):
        # Arrange
        changes = [added("typing-extensions", "4.16.0", purl="pkg:pypi/typing-extensions@4.16.0")]

        # Act
        with self.assertRaises(check.LicenseExceptionError) as raised:
            check.check_changes(changes, self.approved)

        # Assert
        self.assertIn("PyPI typing-extensions 4.16.0", str(raised.exception))

    def test_package_url_without_version_fails(self):
        # Arrange
        changes = [added_python("typing-extensions", "4.16.0", purl="pkg:pypi/typing-extensions")]

        # Act
        with self.assertRaises(check.LicenseExceptionError) as raised:
            check.check_changes(changes, self.approved)

        # Assert
        self.assertIn("PyPI typing-extensions 4.16.0", str(raised.exception))


class ActionIdentityTests(unittest.TestCase):
    def test_namespaced_package_url_keeps_namespace(self):
        # Arrange
        purl = "pkg:nuget/Microsoft/Data.SqlClient@1.0.0"

        # Act
        identity = check.action_identity(purl)

        # Assert
        self.assertEqual(("nuget", "microsoft/data.sqlclient"), identity)

    def test_other_ecosystem_is_ignored(self):
        # Arrange
        purl = "pkg:npm/left-pad@1.3.0"

        # Act
        identity = check.action_identity(purl)

        # Assert
        self.assertIsNone(identity)


class FetchChangesTests(unittest.TestCase):
    def test_all_pages_are_joined(self):
        # Arrange
        pages = [[added("A", "1.0.0")], [added("B", "2.0.0")]]

        def run(command, **kwargs):
            self.assertEqual(["gh", "api", "--paginate", "--slurp"], command[:4])
            return type("Completed", (), {"returncode": 0, "stdout": json.dumps(pages)})()

        # Act
        changes = check.fetch_changes("doka-labs/Example", "a" * 40, "b" * 40, run=run)

        # Assert
        self.assertEqual(["A", "B"], [change["name"] for change in changes])

    def test_failed_read_fails(self):
        # Arrange
        def run(command, **kwargs):
            return type("Completed", (), {"returncode": 1, "stdout": ""})()

        # Act
        with self.assertRaises(check.LicenseExceptionError) as raised:
            check.fetch_changes("doka-labs/Example", "a" * 40, "b" * 40, run=run)

        # Assert
        self.assertIn("could not be read", str(raised.exception))

    def test_short_sha_fails(self):
        # Arrange
        base = "abc"

        # Act
        with self.assertRaises(check.LicenseExceptionError) as raised:
            check.fetch_changes("doka-labs/Example", base, "b" * 40)

        # Assert
        self.assertIn("full commit SHAs", str(raised.exception))


class MainTests(unittest.TestCase):
    def test_invalid_exception_fails_before_reading_the_comparison(self):
        # Arrange
        errors = io.StringIO()
        arguments = ["--exceptions", f"{APPROVED},pkg:pypi/lark@*"]

        # Act
        with contextlib.redirect_stderr(errors):
            code = check.main(arguments)

        # Assert
        self.assertEqual(1, code)
        self.assertIn("exact version", errors.getvalue())

    def test_json_string_transport_is_decoded(self):
        # Arrange
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "changes.json"
            path.write_text(json.dumps(json.dumps([added("Microsoft.Data.SqlClient.SNI.runtime", "6.0.3")])),
                            encoding="utf-8")

            # Act
            code = check.main(["--changes", str(path), "--exceptions", APPROVED])

        # Assert
        self.assertEqual(0, code)

    def test_other_version_exits_with_failure(self):
        # Arrange
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "changes.json"
            path.write_text(json.dumps(json.dumps([added("Microsoft.Data.SqlClient.SNI.runtime", "9.9.9")])),
                            encoding="utf-8")

            errors = io.StringIO()

            # Act
            with contextlib.redirect_stderr(errors):
                code = check.main(["--changes", str(path), "--exceptions", APPROVED])

        # Assert
        self.assertEqual(
            (1, "::error::License exception requires consistent NuGet microsoft.data.sqlclient.sni.runtime 6.0.3 "
                "metadata. Review license files before approving another version.\n"),
            (code, errors.getvalue()))


if __name__ == "__main__":
    unittest.main()
