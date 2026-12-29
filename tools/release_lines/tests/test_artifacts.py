import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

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
        return {"total_count": len(self.entries), "artifacts": [
            {"id": self.identity(index), "name": name, "expired": False}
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

    def test_inventory_accepts_the_exact_limit_and_rejects_the_next_artifact(self):
        for count in (0, 999, 1000, 1001):
            with self.subTest(count=count):
                # Arrange
                entries = [{"id": index, "name": f"results-{index}"} for index in range(count)]
                api = mock.Mock()
                api.request.side_effect = [{"total_count": count, "artifacts": entries[start:start + 100]}
                                           for start in range(0, count + 1, 100)]

                # Act
                if count > 1000:
                    with self.assertRaises(GitHubError):
                        artifacts.listed(api, REPOSITORY, 7)
                else:
                    result = artifacts.listed(api, REPOSITORY, 7)

                # Assert
                if count <= 1000:
                    self.assertEqual(entries, result)
                    self.assertEqual(count // 100 + 1, api.request.call_count)
                else:
                    self.assertEqual(1, api.request.call_count)

    def test_missing_repeated_or_expired_matrix_result_blocks_qualification(self):
        # Arrange
        # WHY: The Doka.Scim release has many runs of the same SQL Server test assembly.
        # A partial response could otherwise silently change the totals of that assembly.
        # https://github.com/doka-labs/Doka.Scim/actions/runs/52137833944
        entry = {"id": 1, "name": "test-results-first", "expired": False}
        for entries in ([entry], [entry, entry], [entry, {**entry, "id": 2, "expired": True}]):
            with self.subTest(entries=entries):
                api = mock.Mock()
                api.request.return_value = {"total_count": 2, "artifacts": entries}
                fetch = mock.Mock()

                # Act
                with self.assertRaises(GitHubError):
                    artifacts.download(api, REPOSITORY, 7, "test-results-*", self.output, fetch=fetch)

                # Assert
                fetch.assert_not_called()
                self.assertEqual([], self.files())

    def test_interrupted_zip_after_http_success_retries_the_same_artifact(self):
        # Arrange
        # WHY: gh can print the success headers before copying the body fails.
        # Only a successful exit makes the ZIP safe to pass to the extractor.
        # https://github.com/cli/cli/blob/v2.106.1/pkg/cmd/api/api.go#L514
        body = archive({"test.trx": b"result"})
        response = b"HTTP/2 200\r\n\r\n" + body
        interrupted = mock.Mock(returncode=1, stdout=response[:-1])
        complete = mock.Mock(returncode=0, stdout=response)

        # Act
        with mock.patch("subprocess.run", side_effect=[interrupted, complete]) as requests, \
                mock.patch("tools.release_lines.github.time.sleep"):
            result = artifacts.content(REPOSITORY, {"id": 42})

        # Assert
        self.assertEqual(body, result)
        self.assertEqual([f"repos/{REPOSITORY}/actions/artifacts/42/zip"] * 2,
                         [call.args[0][-1] for call in requests.call_args_list])

    def test_connection_reset_retries_only_the_last_zip(self):
        # Arrange
        entries = [(f"test-results-{index}", None) for index in range(67)]
        api = Run(entries)
        body = archive({"test.trx": b"\x00\xff\r\n"})
        success = mock.Mock(returncode=0, stdout=b"HTTP/2 200\n\n" + body)
        reset = mock.Mock(returncode=1, stdout=b"")

        # Act
        with mock.patch("subprocess.run", side_effect=[success] * 66 + [reset, success]) as requests, \
                mock.patch("tools.release_lines.github.time.sleep") as sleep:
            names = artifacts.download(api, REPOSITORY, 7, "test-results-*", self.output)

        # Assert
        self.assertEqual(67, len(names))
        routes = [call.args[0][-1] for call in requests.call_args_list]
        self.assertEqual([f"repos/{REPOSITORY}/actions/artifacts/{i}/zip" for i in [*range(67), 66]], routes)
        self.assertIn("Accept: application/vnd.github+json", requests.call_args.args[0])
        self.assertEqual(b"\x00\xff\r\n", (self.output / names[-1] / "test.trx").read_bytes())
        sleep.assert_called_once_with(1)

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
        self.assertEqual("Workflow artifacts listing is inconsistent.", str(raised.exception))
