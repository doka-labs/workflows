import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from tools.release_lines import artifacts
from tools.release_lines.github import GitHubError

REPOSITORY = "doka-labs/Example"


def archive(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as target:
        for name, content in files.items():
            target.writestr(name, content)

    return data.getvalue()


class Run:
    def __init__(self, entries):
        self.entries = entries
        self.fetched = []

    identities = None

    def identity(self, index):
        return self.identities[index] if self.identities else index

    def request(self, route, *arguments, **options):
        return {"artifacts": [{"id": self.identity(index), "name": name, "expired": False}
                              for index, (name, _) in enumerate(self.entries)]}

    def fetch(self, repository, artifact):
        self.fetched.append(artifact["name"])
        return next(content for index, (_, content) in enumerate(self.entries)
                    if self.identity(index) == artifact["id"])


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.output = Path(self.directory.name) / "test-results"

    def download(self, entries, pattern="test-results-*"):
        self.run_api = Run(entries)
        return artifacts.download(self.run_api, REPOSITORY, 7, pattern, self.output, fetch=self.run_api.fetch)

    def files(self):
        return sorted(path.relative_to(self.output).as_posix() for path in self.output.rglob("*") if path.is_file())

    def test_one_matching_artifact_is_extracted_into_a_directory_of_its_name(self):
        # Arrange
        entries = [("test-results-mysql84", archive({"integration.trx": "a"}))]

        # Act
        names = self.download(entries)

        # Assert
        self.assertEqual((["test-results-mysql84"], ["test-results-mysql84/integration.trx"]), (names, self.files()))

    def test_directories_inside_an_archive_stay_below_the_artifact(self):
        # Arrange
        entries = [("test-results-mysql84", archive({"reports/integration.trx": "a"}))]

        # Act
        self.download(entries)

        # Assert
        self.assertEqual(["test-results-mysql84/reports/integration.trx"], self.files())

    def test_only_artifacts_that_match_the_pattern_are_downloaded(self):
        # Arrange
        entries = [("packages", archive({"a.nupkg": "a"})), ("test-results-mysql84", archive({"a.trx": "a"})),
                   ("test-results-mariadb118", archive({"a.trx": "b"}))]

        # Act
        names = self.download(entries)

        # Assert
        self.assertEqual((["test-results-mysql84", "test-results-mariadb118"],
                          ["test-results-mysql84", "test-results-mariadb118"]), (names, self.run_api.fetched))

    def test_artifact_of_a_later_attempt_replaces_the_one_with_the_same_name(self):
        # Arrange
        entries = [("test-results-mysql84", archive({"integration.trx": "second attempt"})),
                   ("test-results-mysql84", archive({"integration.trx": "first attempt"})),
                   ("test-results-mariadb118", archive({"integration.trx": "only attempt"}))]
        self.run_api = Run(entries)
        self.run_api.identities = [30, 10, 20]

        # Act
        names = artifacts.download(self.run_api, REPOSITORY, 7, "test-results-*", self.output,
                                   fetch=self.run_api.fetch)

        # Assert
        self.assertEqual((["test-results-mysql84", "test-results-mariadb118"], "second attempt"),
                         (names, (self.output / "test-results-mysql84" / "integration.trx").read_text()))

    def test_artifact_of_an_earlier_attempt_listed_last_is_not_taken(self):
        # Arrange
        entries = [("test-results-mysql84", archive({"integration.trx": "first attempt"})),
                   ("test-results-mysql84", archive({"integration.trx": "second attempt"}))]
        self.run_api = Run(entries)
        self.run_api.identities = [10, 30]

        # Act
        artifacts.download(self.run_api, REPOSITORY, 7, "test-results-*", self.output, fetch=self.run_api.fetch)

        # Assert
        self.assertEqual((["test-results-mysql84"], "second attempt"),
                         (self.run_api.fetched, (self.output / "test-results-mysql84" / "integration.trx").read_text()))

    def test_member_that_leaves_the_artifact_directory_fails(self):
        # Arrange
        entries = [("test-results-mysql84", archive({"../outside.trx": "a"}))]

        # Act
        with self.assertRaises(GitHubError) as raised:
            self.download(entries)

        # Assert
        self.assertEqual(("The artifact test-results-mysql84 holds the unsafe path '../outside.trx'.", []),
                         (str(raised.exception), self.files()))

    def test_artifact_name_that_is_a_path_fails(self):
        # Arrange
        entries = [("test-results-../x", archive({"a.trx": "a"}))]

        # Act
        with self.assertRaises(GitHubError) as raised:
            self.download(entries)

        # Assert
        self.assertIn("cannot be a directory", str(raised.exception))

    def test_response_without_the_artifact_list_fails(self):
        # Arrange
        self.run_api = Run([])
        self.run_api.request = lambda route, *arguments, **options: []

        # Act
        with self.assertRaises(GitHubError) as raised:
            artifacts.download(self.run_api, REPOSITORY, 7, "*", self.output, fetch=self.run_api.fetch)

        # Assert
        self.assertEqual("The artifact list of the run has no artifacts field.", str(raised.exception))
