"""Minimal GitHub REST client over the GitHub CLI, using the job token from the environment."""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

# WHY: The newest REST API version; requests without the header use 2022-11-28.
# https://docs.github.com/en/rest/about-the-rest-api/api-versions
API_VERSION = "2026-03-10"
# WHY: The response bound of SafeMigrations' coordinator (eng/release/maintenance.py, MAX_JSON_BYTES).
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
FAILURE_CODES = frozenset((
    "failed", "github_http_error", "github_request_failed", "github_invalid_response", "github_response_limit",
    "github_timeout", "github_deadline",
    "policy_invalid", "authority_mismatch", "branch_unprotected", "dispatch_invalid", "child_identity_mismatch",
    "child_visibility_timeout", "child_wait_timeout", "child_result_timeout", "child_failed", "child_state_invalid",
    "jobs_invalid", "jobs_unsuccessful"))


class GitHubError(RuntimeError):
    """A GitHub observation failed; the message is authored text, never an API body."""

    def __init__(self, message: str, *, code: str = "failed", http_status: int | None = None,
                 field: str | None = None, rate_limited: bool = False, retry_after: int | None = None,
                 rate_reset: int | None = None, has_retry_after: bool = False):
        super().__init__(message)
        self.code = code if code in FAILURE_CODES else "failed"
        self.http_status = http_status if type(http_status) is int and 100 <= http_status <= 599 else None
        self.field = field if isinstance(field, str) and re.fullmatch(r"[a-z_]{1,32}", field) else None
        self.rate_limited = rate_limited or http_status == 429 or rate_reset is not None or (
            http_status == 403 and retry_after is not None)
        self.has_retry_after = has_retry_after or retry_after is not None
        self.retry_after = retry_after
        self.rate_reset = rate_reset


def _unique_object(pairs: list[tuple[str, Any]]) -> dict:
    """Reject duplicate JSON names in API responses."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise GitHubError("GitHub response repeats a JSON property.", code="github_invalid_response")

        result[key] = value

    return result


class GitHub:
    """Send bounded REST requests through `gh api`, which reads GH_TOKEN from the environment."""

    def request(self, route: str, method: str = "GET", payload: dict | None = None, *, timeout: float = 60,
                on_exhausted: Callable[[int], None] | None = None) -> Any:
        """Return the parsed JSON body, or None for an empty 204, and raise on any non-2xx status."""
        command = ["gh", "api", "--include", "--hostname", "github.com", "--method", method,
                   "-H", "Accept: application/vnd.github+json", "-H", f"X-GitHub-Api-Version: {API_VERSION}", route]
        if payload is not None:
            command.extend(["--input", "-"])

        try:
            completed = subprocess.run(command, input=json.dumps(payload) if payload is not None else None,
                                       capture_output=True, text=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired as error:
            raise GitHubError(f"GitHub did not answer {method} {route.split('?', 1)[0]} in time.",
                              code="github_timeout") from error

        if len(completed.stdout) > MAX_RESPONSE_BYTES + 65536:
            raise GitHubError("GitHub response exceeded its size bound.", code="github_response_limit")

        # WHY: --include exposes the HTTP status, which the coordinator needs to tell a not-yet-visible run (404)
        # from other failures; stderr and error bodies are untrusted text (as in SafeMigrations' coordinator).
        headers, separator, body = completed.stdout.partition("\r\n\r\n")
        if not separator:
            headers, separator, body = completed.stdout.partition("\n\n")

        first = headers.splitlines()[0] if headers else ""
        status = re.fullmatch(r"HTTP/[0-9.]+ ([1-5][0-9]{2})(?: [^\r\n]*)?", first)
        if not separator or len(headers) > 65536 or status is None:
            code = "github_request_failed" if completed.returncode else "github_invalid_response"
            raise GitHubError("GitHub did not return a bounded HTTP response.", code=code)

        http_status = int(status[1])
        # WHY: GitHub uses these headers to tell clients when an exhausted primary or secondary budget resets.
        # https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api#exceeding-the-rate-limit
        header_values = {}
        for line in headers.splitlines()[1:]:
            key, colon, value = line.partition(":")
            if colon:
                header_values[key.lower()] = value.strip()

        rate_reset = (_numeric_header(header_values, "x-ratelimit-reset")
                      if header_values.get("x-ratelimit-remaining") == "0" else None)
        if not 200 <= http_status <= 299:
            rate_status = http_status in (403, 429)
            # WHY: Identify the failing read without echoing response bodies, repository paths or query values.
            # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands#setting-an-error-message
            path = route.partition("?")[0]
            operation = "workflow jobs" if path.endswith("/jobs") else "API"
            if "/branches/" in path:
                operation = "branch"
            elif "/contents/" in path:
                operation = "repository contents"

            # WHY: Retry-After can be an HTTP date or a delay in seconds. Its presence alone
            # rules out the short job retries. Only GitHub's rate-limit handling needs seconds.
            # https://www.rfc-editor.org/rfc/rfc9110#section-10.2.3
            # https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api#handle-rate-limit-errors-appropriately
            raise GitHubError(f"GitHub {operation} request failed (HTTP {http_status}).", code="github_http_error",
                              http_status=http_status, rate_limited=rate_status and _rate_message(body),
                              has_retry_after="retry-after" in header_values,
                              retry_after=_numeric_header(header_values, "retry-after") if rate_status else None,
                              rate_reset=rate_reset if rate_status else None)

        if completed.returncode:
            raise GitHubError("GitHub request did not complete.", code="github_request_failed")

        if rate_reset is not None and on_exhausted is not None:
            on_exhausted(rate_reset)

        if http_status == 204 and not body.strip():
            return None

        try:
            return json.loads(body, object_pairs_hook=_unique_object)
        except ValueError as error:
            raise GitHubError("GitHub response is not valid JSON.", code="github_invalid_response") from error


def _numeric_header(headers: dict[str, str], name: str) -> int | None:
    value = headers.get(name, "")
    return int(value) if re.fullmatch(r"[0-9]{1,12}", value) else None


def _rate_message(body: str) -> bool:
    try:
        data = json.loads(body)
    except ValueError:
        return False

    message = data.get("message") if isinstance(data, dict) else None
    return isinstance(message, str) and "rate limit" in message.lower()


class PacedGitHub:
    """Share a rolling request budget, a single in-flight call and a cooldown across coordinator threads."""

    def __init__(self, api, *, requests_per_hour: int, clock=time.monotonic, sleep=time.sleep, wall_clock=time.time):
        self._api = api
        self._limit = requests_per_hour
        self._clock = clock
        self._sleep = sleep
        self._wall_clock = wall_clock
        self._lock = threading.Lock()
        self._starts: deque[float] = deque()
        self._ready = float("-inf")

    def _defer_until_reset(self, reset: int) -> None:
        self._ready = max(self._ready, self._clock() + max(0.0, reset - self._wall_clock()))

    def _next_start(self, now: float) -> float:
        while self._starts and self._starts[0] <= now - 3600:
            self._starts.popleft()

        if len(self._starts) == self._limit:
            return max(self._ready, self._starts[0] + 3600)

        return self._ready

    def request(self, route: str, method: str = "GET", payload: dict | None = None, *,
                deadline: float | None = None) -> Any:
        """Pace every request and retry only a rate-limited read that fits its deadline."""
        until = self._clock() + 300 if deadline is None else deadline
        retries = 0
        while self._lock.acquire(timeout=max(0.0, until - self._clock())):
            try:
                now = self._clock()
                start = self._next_start(now)
                if max(now, start) >= until:
                    break

                if start <= now:
                    self._starts.append(now)
                    # WHY: GitHub recommends serial requests and at least a second between writes. Spacing every
                    # call also prevents read bursts while parallel child runs are filling in their identities.
                    # https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api
                    try:
                        return self._api.request(route, method, payload, timeout=min(60, until - now),
                                                 on_exhausted=self._defer_until_reset)
                    except GitHubError as error:
                        # WHY: A server date must not fall through to the default 60-second delay.
                        # https://www.rfc-editor.org/rfc/rfc9110#section-10.2.3
                        if not error.rate_limited or (error.has_retry_after and error.retry_after is None):
                            raise

                        if error.rate_reset is not None:
                            self._defer_until_reset(error.rate_reset)
                        if error.retry_after is not None:
                            self._ready = max(self._ready, self._clock() + error.retry_after)
                        if error.rate_reset is None and error.retry_after is None:
                            self._ready = max(self._ready, self._clock() + 60 * 2 ** retries)

                        # WHY: Dispatch returns the new workflow run ID. Retry observations only, never replay a
                        # mutation when its result is unknown.
                        # https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event
                        if method != "GET" or retries >= 2:
                            raise

                        retries += 1
                        continue
                    finally:
                        self._ready = max(self._ready, self._clock() + 1)
            finally:
                self._lock.release()

            self._sleep(max(0.0, start - self._clock()))

        raise GitHubError("The GitHub request could not complete within its time budget.", code="github_deadline")


def _job_page(api, route: str, deadline: float | None) -> dict:
    # WHY: Retry only this idempotent read, never a dispatch. Leave rate limits and explicit
    # Retry-After delays to the caller. A permanent failure must still prevent attestation.
    # https://www.rfc-editor.org/rfc/rfc9110#section-9.2.2
    # https://docs.github.com/en/rest/using-the-rest-api/troubleshooting-the-rest-api#timeouts
    retries = 0
    while True:
        try:
            return api.request(route) if deadline is None else api.request(route, deadline=deadline)
        except GitHubError as error:
            delay = 2 ** retries
            if (retries >= 2 or error.http_status not in (500, 502, 503, 504) or error.rate_limited
                    or error.has_retry_after
                    or (deadline is not None and time.monotonic() + delay >= deadline)):
                raise

            retries += 1
            time.sleep(delay)


def run_jobs(api, repository: str, run_id: str | int, *, attempt: str | None = None,
             deadline: float | None = None) -> list[dict]:
    """Read the complete latest job list or the exact attempt that produced a report."""
    # WHY: Doka.Scim run 52329988864 returned HTTP 502 at 100 jobs per page. Pages of 25
    # returned all 86 jobs. Keep the 10,000-job bound and allow a final empty page.
    # https://docs.github.com/en/rest/using-the-rest-api/troubleshooting-the-rest-api#timeouts
    # https://docs.github.com/en/rest/actions/workflow-jobs#list-jobs-for-a-workflow-run
    size = 25
    route = f"attempts/{attempt}/jobs?" if attempt is not None else "jobs?filter=latest&"
    jobs, seen, total = [], set(), None

    for page in range(1, 10000 // size + 2):
        path = f"repos/{repository}/actions/runs/{run_id}/{route}per_page={size}&page={page}"
        response = _job_page(api, path, deadline)
        entries = response.get("jobs") if isinstance(response, dict) else None
        count = response.get("total_count") if isinstance(response, dict) else None
        if (type(count) is not int or not 0 < count <= 10000 or not isinstance(entries, list)
                or len(entries) > size or len(jobs) + len(entries) > count or (total is not None and total != count)):
            raise GitHubError("Workflow job listing is inconsistent.", code="jobs_invalid")

        total = count
        for job in entries:
            identity = job.get("id") if isinstance(job, dict) else None
            if type(identity) is not int or identity in seen or not isinstance(job.get("name"), str):
                raise GitHubError("Workflow job listing repeats or lacks a job.", code="jobs_invalid")

            seen.add(identity)
            jobs.append(job)

        # WHY: A full page can coincide with a stale total. A missing matrix row could hide a failed gate.
        if len(entries) < size:
            if len(jobs) != total:
                raise GitHubError("Job listing ended before the reported total.", code="jobs_invalid")

            return jobs

    raise GitHubError("Job listing exceeded its page bound.", code="jobs_invalid")


def failure_observation(error: BaseException) -> dict:
    """Describe a failure for a report with authored categories only, never API text or tokens."""
    result = {"verificationStatus": "failed", "failureCode": "failed"}
    if isinstance(error, GitHubError):
        result["failureCode"] = error.code
        if error.http_status is not None:
            result["httpStatus"] = error.http_status

        if error.field is not None:
            result["field"] = error.field

    return result
