import json
import tempfile
import unittest
from pathlib import Path

from tools.quality_dashboard import config


def settings(enabled=True, prereleases=True, source=False):
    return {"schemaVersion": 1, "enabled": enabled, "includePrereleases": prereleases, "publishSourceText": source}


class ConfigTests(unittest.TestCase):
    def failure(self, value):
        with self.assertRaises(config.ConfigError) as raised:
            config.parse(json.dumps(value))

        return str(raised.exception)

    def test_complete_settings_are_accepted(self):
        # Arrange
        value = settings(source=True)

        # Act
        parsed = config.parse(json.dumps(value))

        # Assert
        self.assertEqual(value, parsed)

    def test_schema_version_must_be_the_integer_one(self):
        for version in (True, 1.0, "1", None, 2):
            with self.subTest(version=version):
                # Arrange
                value = {**settings(), "schemaVersion": version}

                # Act
                message = self.failure(value)

                # Assert
                self.assertIn("schemaVersion 1", message)

    def test_repository_without_the_file_has_no_dashboard(self):
        # Arrange
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        # Act
        loaded = config.load(Path(directory.name))

        # Assert
        self.assertEqual(settings(enabled=False, prereleases=False), loaded)

    def test_settings_with_a_threshold_field_fail(self):
        # Arrange
        value = {**settings(), "patch": None}

        # Act
        message = self.failure(value)

        # Assert
        self.assertIn("with exactly: enabled, includePrereleases, publishSourceText, schemaVersion", message)

    def test_number_instead_of_a_boolean_fails(self):
        # Arrange
        value = {**settings(), "enabled": 1}

        # Act
        message = self.failure(value)

        # Assert
        self.assertEqual("quality-dashboard.json enabled must be true or false.", message)

    def test_source_text_without_a_dashboard_fails(self):
        # Arrange
        value = settings(enabled=False, prereleases=False, source=True)

        # Act
        message = self.failure(value)

        # Assert
        self.assertEqual("quality-dashboard.json enables options of a dashboard that is not enabled.", message)


if __name__ == "__main__":
    unittest.main()
