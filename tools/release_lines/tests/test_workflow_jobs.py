import unittest
from unittest import mock

from tools.release_lines import qualification
from tools.release_lines.github import GitHub, GitHubError, PacedGitHub, run_jobs

REPOSITORY = "doka-labs/Example"
PREFIX = f"repos/{REPOSITORY}/actions/runs/42/jobs?filter=latest&per_page=25&page="


def page(start, end, total=86):
    return {"total_count": total, "jobs": [
        {"id": number, "name": f"tests ({number})", "status": "completed", "conclusion": "success"}
        for number in range(start, end + 1)]}


class WorkflowJobsTests(unittest.TestCase):
    def test_large_matrix_retries_only_the_failed_page_and_keeps_the_last_gate(self):
        # Arrange
        # WHY: The required job in Doka.Scim run 52329988864 was on the last page of 86 jobs.
        # https://github.com/doka-labs/Doka.Scim/actions/runs/52329988864
        api = mock.Mock()
        last = page(76, 86)
        last["jobs"][-1]["name"] = "required / Required"
        api.request.side_effect = [page(1, 25), GitHubError("server", http_status=502),
                                   page(26, 50), page(51, 75), last]

        # Act
        with mock.patch("tools.release_lines.github.time.sleep") as sleep:
            jobs = run_jobs(api, REPOSITORY, "42")
            gates = qualification.require_gate_jobs(jobs, ["required / Required"])

        # Assert
        self.assertEqual(list(range(1, 87)), [job["id"] for job in jobs])
        self.assertEqual(["required / Required"], gates[0]["jobs"])
        expected = [mock.call(f"{PREFIX}{number}") for number in (1, 2, 2, 3, 4)]
        self.assertEqual(expected, api.request.call_args_list)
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
        response = mock.Mock(stdout="HTTP/2.0 502 Bad Gateway\n\nprivate response", returncode=1)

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
        api = mock.Mock()
        api.request.side_effect = GitHubError("server", http_status=502)

        # Act
        with mock.patch("tools.release_lines.github.time.monotonic", return_value=99), \
                mock.patch("tools.release_lines.github.time.sleep") as sleep, \
                self.assertRaises(GitHubError) as raised:
            run_jobs(api, REPOSITORY, 42, deadline=100)

        # Assert
        self.assertEqual(502, raised.exception.http_status)
        api.request.assert_called_once_with(PREFIX + "1", deadline=100)
        sleep.assert_not_called()

    def test_server_wait_instruction_prevents_short_retries_for_every_transient_status(self):
        # WHY: Both forms of Retry-After override the one- and two-second job listing delays.
        # https://www.rfc-editor.org/rfc/rfc9110#section-10.2.3
        for status in (500, 502, 503, 504):
            for value in ("120", "Thu, 31 Dec 2099 23:59:59 GMT", "0"):
                with self.subTest(status=status, value=value):
                    # Arrange
                    response = mock.Mock(stdout=f"HTTP/2.0 {status}\nrEtRy-AfTeR: {value}\n\nbody", returncode=1)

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
                response = mock.Mock(stdout=f"HTTP/2.0 {status}\n{headers}\nbody", returncode=1)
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
                response = mock.Mock(stdout=f"HTTP/2.0 {status}\n\nbody", returncode=1)

                # Act
                with mock.patch("tools.release_lines.github.subprocess.run", return_value=response) as request, \
                        self.assertRaises(GitHubError) as raised:
                    run_jobs(GitHub(), REPOSITORY, "42")

                # Assert
                self.assertEqual(status, raised.exception.http_status)
                self.assertEqual(1, request.call_count)
