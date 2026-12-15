"""Bind a product job's single, explicitly selected upload to the release."""

from __future__ import annotations

import hashlib
import io
import json
import re
import stat
import zipfile
import zlib
from pathlib import Path

from tools.coverage import coverage
from tools.quality_dashboard import reports
from tools.quality_dashboard.reports import ReportError
from tools.release_lines import artifacts


def parse(data: str) -> dict:
    """Reject missing job outputs even when the caller supplied an empty string for one."""
    try:
        value = coverage.decode(data, "quality-reports")
    except coverage.CoverageError as error:
        raise ReportError(str(error)) from error

    fields = {"artifactId", "digest", "attempt", "checkRunId", "reports"}
    if not isinstance(value, dict) or set(value) != fields:
        raise ReportError("Invalid quality-reports declaration.")

    for key in ("artifactId", "checkRunId", "attempt"):
        if not isinstance(value[key], str) or not re.fullmatch("[1-9][0-9]{0,19}", value[key]):
            raise ReportError(f"Invalid report producer {key}.")

    if not isinstance(value["digest"], str) or not re.fullmatch("[0-9a-f]{64}", value["digest"]):
        raise ReportError("Invalid report artifact digest.")

    reports.validate(value["reports"])

    return value


def read_files(data: bytes, expected: set[str]) -> dict[str, bytes]:
    """Read only flat, declared UTF-8 documents. Never extract paths from the archive."""
    files = {}

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for member in archive.infolist():
                name = member.orig_filename

                # WHY: ZIP names need not be unique. Check each original entry before
                # reading it, including names zipfile would truncate at a NUL.
                # https://docs.python.org/3/library/zipfile.html#zipfile.ZipFile.open
                if name not in expected or name in files or stat.S_IFMT(member.external_attr >> 16) not in (
                        0, stat.S_IFREG):
                    raise ReportError("Unexpected, duplicate or non-file report entry.")

                if not 0 < member.file_size <= reports.MAX_BYTES:
                    raise ReportError(f"Empty or oversized report {name}.")

                content = archive.read(member)
                if not content.decode("utf-8-sig").strip() or b"\0" in content:
                    raise ReportError(f"Invalid report text in {name}.")

                files[name] = content
    except (zipfile.BadZipFile, UnicodeError, RuntimeError, zlib.error, EOFError) as error:
        raise ReportError("Invalid report archive or UTF-8 content.") from error

    if files.keys() != expected:
        raise ReportError("The upload lacks declared reports.")

    return files


def collect(api, environment: dict, version: str, delivery: dict, jobs: list[dict], output: Path, *,
            fetch=artifacts.content) -> list[dict]:
    """Check the producer, bind the original HTML digests and pass their bytes to the candidate."""
    repository = environment["GITHUB_REPOSITORY"]
    run = int(environment["GITHUB_RUN_ID"])
    commit = environment["GITHUB_SHA"]
    attempt = delivery["attempt"]
    check = delivery["checkRunId"]

    # WHY: A successful producer can survive a partial rerun. Use the exact
    # attempt and check run passed through needs, never a newest-name lookup.
    # https://docs.github.com/en/rest/actions/workflow-jobs#list-jobs-for-a-workflow-run-attempt
    # https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#job-context
    matches = [job for job in jobs if str(job.get("check_run_url")).endswith(f"/check-runs/{check}")]
    if (int(attempt) > int(environment["GITHUB_RUN_ATTEMPT"]) or len(matches) != 1
            or matches[0].get("run_id") != run or matches[0].get("head_sha") != commit
            or matches[0].get("conclusion") != "success"):
        raise ReportError("The report producer is not a unique successful job of this run and attempt.")

    # WHY: The artifact API identifies the run but not the uploading job. The
    # trusted producer supplies its upload step's ID and digest directly. The
    # name additionally binds the version, attempt and check to that upload.
    # https://docs.github.com/en/rest/actions/artifacts#get-an-artifact
    # https://github.com/actions/upload-artifact/blob/cf430e030ddbb5b0abf93d22962f4752f3646cd9/action.yml#L45-L67
    identity = delivery["artifactId"]
    artifact = api.request(f"repos/{repository}/actions/artifacts/{identity}")
    if not isinstance(artifact, dict) or not isinstance(artifact.get("workflow_run"), dict):
        raise ReportError("The report artifact has no run identity.")

    origin = artifact["workflow_run"]
    limit = (reports.MAX_REPORTS + 1) * reports.MAX_BYTES

    if (artifact.get("id") != int(identity) or artifact.get("expired") is not False
            or artifact.get("name") != f"quality-reports-v{version}-{attempt}-{check}"
            or origin.get("id") != run or origin.get("head_sha") != commit
            or artifact.get("digest") != "sha256:" + delivery["digest"]
            or type(artifact.get("size_in_bytes")) is not int or not 0 < artifact["size_in_bytes"] <= limit):
        raise ReportError("The report artifact does not match the declared release upload.")

    data = fetch(repository, artifact)
    if len(data) > limit or hashlib.sha256(data).hexdigest() != delivery["digest"]:
        raise ReportError("The report archive differs from the producer upload.")

    files = read_files(data, {item["asset"] for item in delivery["reports"]})
    bundle = {name: reports.encode(content) for name, content in files.items()}
    (output / reports.BUNDLE).write_text(json.dumps(bundle), encoding="ascii")

    return [{**item, "sha256": hashlib.sha256(files[item["asset"]]).hexdigest()} for item in delivery["reports"]]
