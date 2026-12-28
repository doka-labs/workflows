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

    def test_exact_link_hosts_are_accepted(self):
        for hosts in ([], ["github.com", "www.rfc-editor.org", "xn--bcher-kva.example"],
                      [f"h{index}.example" for index in range(32)], [".".join(["a" * 63] * 3 + ["b" * 61])]):
            with self.subTest(hosts=hosts):
                # Arrange
                value = {**settings(), "reportLinkHosts": hosts}

                # Act
                parsed = config.parse(json.dumps(value))

                # Assert
                self.assertEqual(hosts, parsed["reportLinkHosts"])

    def test_link_hosts_other_than_exact_names_fail(self):
        for hosts in ("github.com", None, {"github.com": True}, [1], [""], ["*"], ["*.github.com"],
                      ["https://github.com"], ["github.com/"], ["github.com:443"], ["user@github.com"],
                      ["GitHub.com"], ["github.com."], [".github.com"], ["github..com"], ["-a.com"], ["a-.com"],
                      ["localhost"], ["127.0.0.1"], ["example.0x7f"], ["b\u00fccher.example"], ["github.com\n"],
                      ["</script>.com"], ["a" * 64 + ".com"], [".".join(["a" * 63] * 3 + ["b" * 62])],
                      ["github.com", "github.com"], [f"h{index}.example" for index in range(33)]):
            with self.subTest(hosts=hosts):
                # Arrange
                value = {**settings(), "reportLinkHosts": hosts}

                # Act
                message = self.failure(value)

                # Assert
                self.assertIn("reportLinkHosts must list", message)

    def test_link_hosts_without_a_dashboard_fail(self):
        # Arrange
        value = {**settings(enabled=False, prereleases=False), "reportLinkHosts": ["github.com"]}

        # Act
        message = self.failure(value)

        # Assert
        self.assertIn("not enabled", message)

    def test_source_text_without_a_dashboard_fails(self):
        # Arrange
        value = settings(enabled=False, prereleases=False, source=True)

        # Act
        message = self.failure(value)

        # Assert
        self.assertEqual("quality-dashboard.json enables options of a dashboard that is not enabled.", message)


if __name__ == "__main__":
    unittest.main()
