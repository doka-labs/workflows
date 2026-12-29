import json
import unittest
from unittest import mock

from tools.release_lines import qualification
from tools.release_lines.github import GitHub, GitHubError, PacedGitHub, run_jobs
from tools.release_publication import publication

REPOSITORY = "doka-labs/Example"
PREFIX = f"repos/{REPOSITORY}/actions/runs/42/jobs?filter=latest&per_page=25&page="


def page(start, end, total=86):
    return {"total_count": total, "jobs": [
        {"id": number, "name": f"tests ({number})", "status": "completed", "conclusion": "success"}
        for number in range(start, end + 1)]}


class GitHubReadTests(unittest.TestCase):
    def test_branch_policy_and_release_reads_recover_within_their_original_budget(self):
        for path in ("branches/main", "contents/.github/release-policy.json", "releases", "actions/runs/42/artifacts"):
            with self.subTest(path=path):
                # Arrange
                responses = [mock.Mock(stdout=b"HTTP/2 502\n\nbody", returncode=1),
                             mock.Mock(stdout=b"HTTP/2 200\n\n{}", returncode=0)]

                # Act
                with mock.patch("subprocess.run", side_effect=responses) as requests, \
                        mock.patch("tools.release_lines.github.time.monotonic", side_effect=[0, 3, 4]), \
                        mock.patch("tools.release_lines.github.time.sleep") as sleep:
                    result = GitHub().request(f"repos/{REPOSITORY}/{path}")

                # Assert
                self.assertEqual({}, result)
                self.assertEqual([60, 56], [call.kwargs["timeout"] for call in requests.call_args_list])
                sleep.assert_called_once_with(1)

    def test_an_unknown_write_outcome_never_replays_a_mutation(self):
        # WHY: The server may have applied the write before the connection failed.
        # https://www.rfc-editor.org/rfc/rfc9110#section-9.2.2
        for method in ("POST", "PATCH", "DELETE"):
            for output in (b"", b"HTTP/2 502\n\nbody"):
                with self.subTest(method=method, output=output):
                    # Arrange
                    response = mock.Mock(stdout=output, returncode=1)

                    # Act
                    with mock.patch("subprocess.run", return_value=response) as request, \
                            self.assertRaises(GitHubError):
                        GitHub().request(f"repos/{REPOSITORY}/releases/7", method)

                    # Assert
                    self.assertEqual(1, request.call_count)

    def test_download_rejects_both_short_and_oversized_release_assets(self):
        # Arrange
        # WHY: The release API gives the size in bytes independently of the download.
        # A successful transfer alone cannot establish that the expected file arrived.
        # https://docs.github.com/en/rest/releases/assets#get-a-release-asset
        asset = {"id": 9, "name": "candidate.json", "size": 2}

        for data in (b"{", b"{}\n"):
            with self.subTest(data=data):
                # Act
                with mock.patch.object(GitHub, "request", return_value=data), \
                        self.assertRaises(publication.PublicationError) as raised:
                    publication.asset_bytes(REPOSITORY, asset)

                # Assert
                self.assertIn(asset["name"], str(raised.exception))

    def test_asset_retry_preserves_arbitrary_bytes_and_does_not_repeat_the_first_file(self):
        # Arrange
        payload = b"\xff\x00\r\n\r\n\n"
        success = mock.Mock(stdout=b"HTTP/1.1 200 OK\r\n\r\n" + payload, returncode=0)
        failure = mock.Mock(stdout=b"HTTP/2 504\n\nbody", returncode=1)
        assets = [{"id": number, "name": f"{number}.nupkg", "size": len(payload)} for number in (1, 2)]

        # Act
        with mock.patch("subprocess.run", side_effect=[success, failure, success]) as requests, \
                mock.patch("tools.release_lines.github.time.sleep"):
            data = [publication.asset_bytes(REPOSITORY, asset) for asset in assets]

        # Assert
        self.assertEqual([payload, payload], data)
        routes = [call.args[0][-1] for call in requests.call_args_list]
        self.assertEqual([f"repos/{REPOSITORY}/releases/assets/{i}" for i in (1, 2, 2)], routes)
        self.assertIn("Accept: application/octet-stream", requests.call_args.args[0])


class WorkflowJobsTests(unittest.TestCase):
    def test_large_matrix_retries_only_the_failed_page_and_keeps_the_last_gate(self):
        # Arrange
        # WHY: The required job in Doka.Scim run 52329988864 was on the last page of 86 jobs.
        # https://github.com/doka-labs/Doka.Scim/actions/runs/52329988864
        last = page(76, 86)
        last["jobs"][-1]["name"] = "required / Required"
        responses = [mock.Mock(stdout=b"HTTP/2 200\n\n" + json.dumps(body).encode(), returncode=0)
                     for body in (page(1, 25), page(26, 50), page(51, 75), last)]
        responses.insert(1, mock.Mock(stdout=b"HTTP/2 502\n\nbody", returncode=1))

        # Act
        with mock.patch("tools.release_lines.github.subprocess.run", side_effect=responses) as request, \
                mock.patch("tools.release_lines.github.time.sleep") as sleep:
            jobs = run_jobs(GitHub(), REPOSITORY, "42")
            gates = qualification.require_gate_jobs(jobs, ["required / Required"])

        # Assert
        self.assertEqual(list(range(1, 87)), [job["id"] for job in jobs])
        self.assertEqual(["required / Required"], gates[0]["jobs"])
        expected = [f"{PREFIX}{number}" for number in (1, 2, 2, 3, 4)]
        self.assertEqual(expected, [call.args[0][-1] for call in request.call_args_list])
        sleep.assert_called_once_with(1)

    def test_late_failed_matrix_row_blocks_an_otherwise_green_gate(self):
        # Arrange
        api = mock.Mock()
        last = page(26, 26, 26)
        last["jobs"][0]["conclusion"] = "failure"
        api.request.side_effect = [page(1, 25, 26), last]

        # Act
        with self.assertRaises(qualification.QualificationError) as raised:
            qualification.require_gate_jobs(run_jobs(api, REPOSITORY, "42"), ["tests"])

        # Assert
        self.assertIn("unsuccessful", str(raised.exception))

    def test_exact_page_boundary_requires_the_empty_page(self):
        # Arrange
        api = mock.Mock()
        api.request.side_effect = [page(1, 25, 25), page(26, 25, 25)]

        # Act
        jobs = run_jobs(api, REPOSITORY, "42")

        # Assert
        self.assertEqual(25, len(jobs))
        self.assertEqual([mock.call(PREFIX + "1"), mock.call(PREFIX + "2")], api.request.call_args_list)

    def test_missing_repeated_or_moving_rows_fail_closed(self):
        for last in (page(26, 25, 26), page(25, 25, 26), page(26, 27, 27), page(26, 27, 26)):
            with self.subTest(last=last):
                # Arrange
                api = mock.Mock()
                api.request.side_effect = [page(1, 25, 26), last]

                # Act
                with self.assertRaises(GitHubError) as raised:
                    run_jobs(api, REPOSITORY, "42")

                # Assert
                self.assertEqual("jobs_invalid", raised.exception.code)

    def test_exhausted_retries_report_the_status_without_the_response_body(self):
        # Arrange
        response = mock.Mock(stdout=b"HTTP/2.0 502 Bad Gateway\n\nprivate response", returncode=1)

        # Act
        with mock.patch("tools.release_lines.github.subprocess.run", return_value=response) as request, \
                mock.patch("tools.release_lines.github.time.sleep") as sleep, \
                self.assertRaises(GitHubError) as raised:
            run_jobs(GitHub(), REPOSITORY, "42")

        # Assert
        self.assertEqual(3, request.call_count)
        self.assertEqual([mock.call(1), mock.call(2)], sleep.call_args_list)
        self.assertEqual("GitHub workflow jobs request failed (HTTP 502).", str(raised.exception))

    def test_coordinator_deadline_prevents_a_retry_that_cannot_start_in_time(self):
        # Arrange
        transport = mock.Mock()
        transport.request.side_effect = GitHubError("server", http_status=502)
        sleep = mock.Mock(side_effect=AssertionError("Delay beyond deadline"))
        api = PacedGitHub(transport, requests_per_hour=480, clock=lambda: 99, sleep=sleep)

        # Act
        with self.assertRaises(GitHubError) as raised:
            run_jobs(api, REPOSITORY, 42, deadline=100)

        # Assert
        self.assertEqual("github_deadline", raised.exception.code)
        self.assertEqual(1, transport.request.call_count)
        sleep.assert_not_called()

    def test_server_wait_instruction_prevents_short_retries_for_every_transient_status(self):
        # WHY: Both forms of Retry-After override the one- and two-second job listing delays.
        # https://www.rfc-editor.org/rfc/rfc9110#section-10.2.3
        for status in (500, 502, 503, 504):
            for value in ("120", "Thu, 31 Dec 2099 23:59:59 GMT", "0"):
                with self.subTest(status=status, value=value):
                    # Arrange
                    response = mock.Mock(stdout=f"HTTP/2.0 {status}\nrEtRy-AfTeR: {value}\n\nbody".encode(), returncode=1)

                    # Act
                    with mock.patch("tools.release_lines.github.subprocess.run", return_value=response) as request, \
                            mock.patch("tools.release_lines.github.time.sleep") as sleep, \
                            self.assertRaises(GitHubError) as raised:
                        run_jobs(GitHub(), REPOSITORY, "42")

                    # Assert
                    self.assertEqual(status, raised.exception.http_status)
                    self.assertFalse(raised.exception.rate_limited)
                    self.assertEqual(1, request.call_count)
                    sleep.assert_not_called()

    def test_paced_reader_does_not_replace_a_server_date_with_a_default_delay(self):
        for status in (403, 429, 502, 503):
            with self.subTest(status=status):
                # Arrange
                headers = "Retry-After: Thu, 31 Dec 2099 23:59:59 GMT\n"
                response = mock.Mock(stdout=f"HTTP/2.0 {status}\n{headers}\nbody".encode(), returncode=1)
                sleep = mock.Mock(side_effect=AssertionError("Unexpected fallback delay"))
                api = PacedGitHub(GitHub(), requests_per_hour=480, sleep=sleep)

                # Act
                with mock.patch("tools.release_lines.github.subprocess.run", return_value=response) as request, \
                        mock.patch("tools.release_lines.github.time.sleep", sleep), \
                        self.assertRaises(GitHubError) as raised:
                    run_jobs(api, REPOSITORY, 42)

                # Assert
                self.assertEqual(status, raised.exception.http_status)
                self.assertEqual(1, request.call_count)

    def test_no_retry_for_access_errors_or_rate_limits(self):
        for status in (401, 403, 404, 429):
            with self.subTest(status=status):
                # Arrange
                response = mock.Mock(stdout=f"HTTP/2.0 {status}\n\nbody".encode(), returncode=1)

                # Act
                with mock.patch("tools.release_lines.github.subprocess.run", return_value=response) as request, \
                        self.assertRaises(GitHubError) as raised:
                    run_jobs(GitHub(), REPOSITORY, "42")

                # Assert
                self.assertEqual(status, raised.exception.http_status)
                self.assertEqual(1, request.call_count)
