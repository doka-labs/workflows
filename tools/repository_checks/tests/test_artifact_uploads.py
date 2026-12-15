import unittest
from pathlib import Path

from tools.repository_checks import artifact_uploads

ROOT = Path(__file__).resolve().parents[3]


def workflow(with_block):
    return ("jobs:\n  a:\n    runs-on: ubuntu-26.04\n    steps:\n"
            "      - name: Upload\n        uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9\n"
            "        with:\n" + with_block +
            "      - name: Next\n        run: \"true\"\n")


class RepositoryTests(unittest.TestCase):
    def test_every_upload_of_this_repository_passes(self):
        # Arrange
        root = ROOT

        # Act
        count = artifact_uploads.check_repository(root)

        # Assert
        self.assertGreaterEqual(count, 2)


class CheckWorkflowTests(unittest.TestCase):
    def check(self, with_block):
        return artifact_uploads.check_workflow(workflow(with_block), "test.yml")

    def failure(self, with_block):
        with self.assertRaises(artifact_uploads.UploadError) as raised:
            self.check(with_block)

        return str(raised.exception)

    def test_named_text_files_pass(self):
        # Arrange
        block = ("          name: evidence\n          path: |\n            out/summary.json\n"
                 "            out/restore.log\n          retention-days: 30\n")

        # Act
        count = self.check(block)

        # Assert
        self.assertEqual(1, count)

    def test_single_path_value_passes(self):
        # Arrange
        block = "          path: ${{ runner.temp }}/release-lines/report.json\n"

        # Act
        count = self.check(block)

        # Assert
        self.assertEqual(1, count)

    def test_single_text_file_uses_the_yaml_value(self):
        for value in ("out/a.json", '"out/a.json"', "out/a.json # evidence", "'out/a.json' # evidence",
                      "out/a#1.json", '"out/a #1.json" # evidence', "'out/it''s #1.json'",
                      "| # evidence\n            out/a.json"):
            with self.subTest(value=value):
                # Arrange
                block = f"          path: {value}\n"

                # Act
                count = self.check(block)

                # Assert
                self.assertEqual(1, count)

    def test_quoted_path_is_checked_after_the_action_trims_it(self):
        for value in ('" !out/file.json"', "'  !out/file.json  '", '"\ufeff!out/file.json"'):
            with self.subTest(value=value):
                # Arrange
                block = f"          path: {value} # evidence\n"

                # Act
                message = self.failure(block)

                # Assert
                self.assertIn("'!out/file.json' is a pattern", message)

    def test_leading_space_does_not_hide_a_parent_directory(self):
        # Arrange
        block = "          path: ' ../outside.json'\n"

        # Act
        message = self.failure(block)

        # Assert
        self.assertIn("'../outside.json' is not a single file", message)

    def test_outer_spaces_are_removed_without_losing_the_quoted_hash(self):
        # Arrange
        block = '          path: " out/a #1.json " # evidence\n'

        # Act
        count = self.check(block)

        # Assert
        self.assertEqual(1, count)

    def test_less_indented_comment_ends_literal_content(self):
        for indent in (8, 10, 11):
            with self.subTest(indent=indent):
                # Arrange
                block = ("          path: |- # evidence\n            out/a.json\n"
                         + " " * indent + "# comment\n            # another comment\n"
                         "          compression-level: 6\n")

                # Act
                count = self.check(block)

                # Assert
                self.assertEqual(1, count)

    def test_hash_at_literal_content_indentation_is_a_path(self):
        # Arrange
        block = "          path: |\n            out/a.json\n            # binary.exe\n"

        # Act
        message = self.failure(block)

        # Assert
        self.assertIn("'# binary.exe' is not a text evidence file", message)

    def test_comment_cannot_supply_a_text_extension(self):
        for value in ("out/a.exe", "out/a.exe # see log.txt", '"out/a.exe"\t# see log.txt'):
            with self.subTest(value=value):
                # Arrange
                block = f"          path: {value}\n"

                # Act
                message = self.failure(block)

                # Assert
                self.assertIn("'out/a.exe' is not a text evidence file", message)

    def test_hash_inside_a_path_is_data(self):
        for value in ('"out/a.json # bad.exe"', "'out/a.json # bad.exe'", "|\n            out/a.json # bad.exe"):
            with self.subTest(value=value):
                # Arrange
                block = f"          path: {value}\n"

                # Act
                message = self.failure(block)

                # Assert
                self.assertIn("'out/a.json # bad.exe' is not a text evidence file", message)

    def test_comment_cannot_hide_disabled_compression(self):
        for value in ("0 # test", "'0' # test", '"0" # test', "|\n            0"):
            with self.subTest(value=value):
                # Arrange
                block = f"          path: out/a.json\n          compression-level: {value}\n"

                # Act
                message = self.failure(block)

                # Assert
                self.assertIn("compression-level 0", message)

    def test_literal_content_cannot_override_an_input(self):
        # Arrange
        block = ("          name: |\n            compression-level: 0\n"
                 "          path: out/a.json\n          compression-level: '6' # compressed\n")

        # Act
        count = self.check(block)

        # Assert
        self.assertEqual(1, count)

    def test_nonliteral_compression_level_fails_closed(self):
        # Arrange
        block = "          path: out/a.json\n          compression-level: ${{ inputs.level }}\n"

        # Act
        message = self.failure(block)

        # Assert
        self.assertIn("unsupported compression-level", message)

    def test_ambiguous_path_fails_closed(self):
        for value in ("| # empty", ">\n            out/a.json", '"out/a.exe" out/a.json',
                      "out/a.json\n            bad.exe", "out/a.json\n          path: bad.exe"):
            with self.subTest(value=value):
                # Arrange
                block = f"          path: {value}\n"

                # Act
                message = self.failure(block)

                # Assert
                self.assertIn("path", message)

    def test_directory_fails(self):
        # Arrange
        block = "          path: |\n            out/summary.json\n            artifacts/ef-tooling/mariadb\n"

        # Act
        message = self.failure(block)

        # Assert
        self.assertIn("'artifacts/ef-tooling/mariadb' is not a text evidence file", message)

    def test_pattern_fails(self):
        # Arrange
        block = "          path: '**/TestResults/*.trx'\n"

        # Act
        message = self.failure(block)

        # Assert
        self.assertIn("is a pattern", message)

    def test_binary_file_fails(self):
        # Arrange
        block = "          path: artifacts/ef-tooling/efbundle.exe\n"

        # Act
        message = self.failure(block)

        # Assert
        self.assertIn("not a text evidence file", message)

    def test_uncompressed_upload_fails(self):
        # Arrange
        block = "          path: out/summary.json\n          compression-level: 0\n"

        # Act
        message = self.failure(block)

        # Assert
        self.assertIn("compression-level 0", message)

    def test_path_outside_workspace_fails(self):
        # Arrange
        block = "          path: ../other/summary.json\n"

        # Act
        message = self.failure(block)

        # Assert
        self.assertIn("not a single file inside the workspace", message)

    def test_exclusion_pattern_fails(self):
        # Arrange
        block = "          path: |\n            out/summary.json\n            !out/cache.json\n"

        # Act
        message = self.failure(block)

        # Assert
        self.assertIn("is a pattern", message)

    def test_upload_without_path_fails(self):
        # Arrange
        block = "          name: evidence\n"

        # Act
        message = self.failure(block)

        # Assert
        self.assertIn("no path input", message)


class ScannerReachTests(unittest.TestCase):
    def test_inline_separation_whitespace_is_checked(self):
        # Arrange
        texts = [workflow("          path: out/*.nupkg\n").replace("uses: ", f"uses:{separator}")
                 for separator in ("  ", "\t")]
        messages = []

        # Act
        for text in texts:
            try:
                artifact_uploads.check_workflow(text, "test.yml")
                messages.append("")
            except artifact_uploads.UploadError as error:
                messages.append(str(error))

        # Assert
        self.assertEqual(2, sum("is a pattern" in message for message in messages))

    def test_quoted_uses_is_checked(self):
        # Arrange
        text = workflow("          path: out/*.nupkg\n").replace("uses: actions/", 'uses: "actions/').replace(
            "62f4752f3646cd9\n", '62f4752f3646cd9"\n', 1)

        # Act
        with self.assertRaises(artifact_uploads.UploadError) as raised:
            artifact_uploads.check_workflow(text, "test.yml")

        # Assert
        self.assertIn("is a pattern", str(raised.exception))

    def test_yaml_extension_is_checked(self):
        # Arrange
        import tempfile

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        workflows = Path(directory.name) / ".github" / "workflows"
        workflows.mkdir(parents=True)
        (workflows / "release.yaml").write_text(workflow("          path: out/*.nupkg\n"), encoding="utf-8")

        # Act
        with self.assertRaises(artifact_uploads.UploadError) as raised:
            artifact_uploads.check_repository(Path(directory.name))

        # Assert
        self.assertIn("release.yaml", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
