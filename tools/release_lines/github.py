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


def _retry_delay(method: str, error: GitHubError, retries: int) -> int | None:
    # WHY: A GET can recover after a transport failure, an internal server error (500)
    # or a gateway or availability problem (502-504). An unsupported operation (501)
    # will not improve with a short wait. Leave rate limits and Retry-After to the caller.
    # Our two retries wait one then two seconds to space out requests while spending
    # at most three seconds of the original budget on short backoff.
    # https://www.rfc-editor.org/rfc/rfc9110#section-15.6
    # https://docs.github.com/en/rest/using-the-rest-api/troubleshooting-the-rest-api#timeouts
    if method != "GET" or retries >= 2 or error.rate_limited or error.has_retry_after:
        return None

    if error.http_status in (500, 502, 503, 504) or error.code in ("github_timeout", "github_request_failed"):
        return 2 ** retries

    return None


class GitHub:
    """Send bounded REST requests through `gh api`, which reads GH_TOKEN from the environment."""

    def request(self, route: str, method: str = "GET", payload: dict | None = None, *, timeout: float = 60,
                on_exhausted: Callable[[int], None] | None = None, binary: bool = False,
                retry: bool = True) -> Any:
        """Retry only the affected GET within the original time budget."""
        # WHY: Never replay a mutation whose outcome is unknown. The paced client counts
        # its own retries against its shared budget and therefore requests single attempts.
        # https://www.rfc-editor.org/rfc/rfc9110#section-9.2.2
        deadline = time.monotonic() + timeout
        remaining = timeout
        retries = 0
        while True:
            try:
                return self._send(route, method, payload, remaining, on_exhausted, binary)
            except GitHubError as error:
                delay = _retry_delay(method, error, retries)
                if not retry or delay is None or time.monotonic() + delay >= deadline:
                    raise

                time.sleep(delay)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise

                retries += 1

    def _send(self, route: str, method: str, payload: dict | None, timeout: float,
              on_exhausted: Callable[[int], None] | None, binary: bool) -> Any:
        # WHY: --include exposes the final status even for a redirected ZIP. Split the headers
        # before decoding so arbitrary package bytes and line endings survive unchanged.
        # https://cli.github.com/manual/gh_api

        # WHY: Request octet-stream to get release asset bytes instead of metadata.
        # The Actions ZIP endpoint rejected that header with HTTP 415 when replaying
        # Doka.Scim run 52137833944. Its standard REST request redirects to the ZIP.
        # https://docs.github.com/en/rest/actions/artifacts#download-an-artifact
        # https://docs.github.com/en/rest/releases/assets#get-a-release-asset
        asset = binary and "/releases/assets/" in route
        accept = "application/octet-stream" if asset else "application/vnd.github+json"
        command = ["gh", "api", "--include", "--hostname", "github.com", "--method", method,
                   "-H", f"Accept: {accept}", "-H", f"X-GitHub-Api-Version: {API_VERSION}", route]
        if payload is not None:
            command.extend(["--input", "-"])

        try:
            completed = subprocess.run(command, input=json.dumps(payload).encode() if payload is not None else None,
                                       capture_output=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired as error:
            raise GitHubError(f"GitHub did not answer {method} {route.split('?', 1)[0]} in time.",
                              code="github_timeout") from error

        if not binary and len(completed.stdout) > MAX_RESPONSE_BYTES + 65536:
            raise GitHubError("GitHub response exceeded its size bound.", code="github_response_limit")

        # WHY: --include exposes the HTTP status, which the coordinator needs to tell a not-yet-visible run (404)
        # from other failures; stderr and error bodies are untrusted text (as in SafeMigrations' coordinator).
        boundary = re.search(rb"\r?\n\r?\n", completed.stdout[:65540])
        headers = completed.stdout[:boundary.start()].decode("latin-1") if boundary else ""
        first = headers.splitlines()[0] if headers else ""
        status = re.fullmatch(r"HTTP/[0-9.]+ ([1-5][0-9]{2})(?: [^\r\n]*)?", first)
        if boundary is None or len(headers) > 65536 or status is None:
            code = "github_request_failed" if completed.returncode else "github_invalid_response"
            raise GitHubError("GitHub did not return a bounded HTTP response.", code=code)

        body = completed.stdout[boundary.end():]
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
            # rules out short retries. Only GitHub's rate-limit handling needs seconds.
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

        if binary:
            return body

        if http_status == 204 and not body.strip():
            return None

        try:
            return json.loads(body, object_pairs_hook=_unique_object)
        except ValueError as error:
            raise GitHubError("GitHub response is not valid JSON.", code="github_invalid_response") from error


def _numeric_header(headers: dict[str, str], name: str) -> int | None:
    value = headers.get(name, "")
    return int(value) if re.fullmatch(r"[0-9]{1,12}", value) else None


def _rate_message(body: bytes) -> bool:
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
        """Count every attempt against the shared budget and the caller's deadline."""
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
                                                 on_exhausted=self._defer_until_reset, retry=False)
                    except GitHubError as error:
                        delay = _retry_delay(method, error, retries)
                        if delay is not None:
                            self._ready = max(self._ready, self._clock() + delay)
                            retries += 1
                            continue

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


def run_jobs(api, repository: str, run_id: str | int, *, attempt: str | None = None,
             deadline: float | None = None) -> list[dict]:
    """Read the complete latest job list or the exact attempt that produced a report."""
    # WHY: Reading Doka.Scim's 86 jobs returned HTTP 502 at 100 jobs per page.
    # Pages of 25 reached the required gate on page four and let us retry just one page.
    # https://github.com/doka-labs/Doka.Scim/actions/runs/52329988864
    # https://docs.github.com/en/rest/using-the-rest-api/troubleshooting-the-rest-api#timeouts
    route = f"attempts/{attempt}/jobs?" if attempt is not None else "jobs?filter=latest&"
    return run_items(api, f"repos/{repository}/actions/runs/{run_id}/{route}", "jobs",
                     size=25, limit=10000, deadline=deadline)


def run_items(api, route: str, field: str, *, size: int, limit: int, deadline: float | None = None) -> list[dict]:
    """Validate all pages before filtering expired artifacts or selecting gate jobs."""
    # WHY: A missing matrix row can hide a failure or drop an entire test run from the evidence.
    # Both endpoints return total_count and numeric IDs. Count all rows, including expired artifacts.
    # https://docs.github.com/en/rest/actions/artifacts#list-workflow-run-artifacts
    # https://docs.github.com/en/rest/actions/workflow-jobs#list-jobs-for-a-workflow-run
    items, seen, total = [], set(), None
    code = "jobs_invalid" if field == "jobs" else "github_invalid_response"
    for page in range(1, limit // size + 2):
        path = f"{route}per_page={size}&page={page}"
        response = api.request(path) if deadline is None else api.request(path, deadline=deadline)
        entries = response.get(field) if isinstance(response, dict) else None
        count = response.get("total_count") if isinstance(response, dict) else None
        if (type(count) is not int or not 0 <= count <= limit or (field == "jobs" and count == 0)
                or not isinstance(entries, list) or len(entries) > size or len(items) + len(entries) > count
                or (total is not None and total != count)):
            raise GitHubError(f"Workflow {field} listing is inconsistent.", code=code)

        total = count
        for item in entries:
            identity = item.get("id") if isinstance(item, dict) else None
            if type(identity) is not int or identity in seen or not isinstance(item.get("name"), str):
                raise GitHubError(f"Workflow {field} listing repeats or lacks an entry.", code=code)

            seen.add(identity)
            items.append(item)

        # WHY: A full page can coincide with a stale total. Allow a final empty page even at the limit.
        if len(entries) < size:
            if len(items) != total:
                raise GitHubError(f"Workflow {field} listing ended before the reported total.", code=code)

            return items

    raise GitHubError(f"Workflow {field} listing exceeded its page bound.", code=code)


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
