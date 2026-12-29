"""The counts of each test run of a release.

quality-evidence.json names every result file of a test project by its digest
and gives one sum for the project. The run and the counts of each file come
from the attested qualification of the release, which records them since
0.9.0. For a release qualified before, the result files themselves are read
while they remain artifacts of the release run: a file counts only when its
bytes have the digest the evidence names.
"""

from __future__ import annotations

import copy
import hashlib
import io
import subprocess
import tempfile
import zipfile
from pathlib import Path

from tools.coverage import coverage
from tools.quality_dashboard import quality
from tools.release_lines import artifacts, qualification
from tools.release_lines.github import GitHubError


def _complete(document: dict) -> bool:
    return all(set(entry) == quality.RESULT_FIELDS for item in document["tests"] for entry in item["results"])


def _merge(document: dict, found: dict[tuple[str, str], dict]) -> dict | None:
    """Return the evidence with the given run and counts of every result file, or None when one is missing."""
    tests = copy.deepcopy(document["tests"])
    for item in tests:
        for entry in item["results"]:
            counts = found.get((entry["sha256"], item["assembly"]))
            if counts is None:
                return None

            entry.update(counts)

    merged = {**document, "tests": tests}
    # WHY: The sums of the evidence are attested; runs that do not add up to them are not shown.
    quality.check(merged)
    return merged


def attested(document: dict, predicate: dict) -> dict | None:
    """Return the evidence with the runs the attested qualification records, or None when it records none."""
    found = {}
    for item in predicate.get("tests", []):
        for entry in item.get("trx", []):
            if not {"run", "passed", "skipped"} <= set(entry):
                return None

            found[(entry["sha256"], item["assembly"])] = {name: entry[name] for name in ("run", "passed", "skipped")}

    try:
        return _merge(document, found)
    except coverage.CoverageError:
        return None


def _counts(data: bytes) -> dict[str, dict[str, int]]:
    """Return passed and skipped results per assembly of one result file."""
    with tempfile.TemporaryDirectory(prefix="result-file-") as directory:
        path = Path(directory) / "results.trx"
        path.write_bytes(data)
        counts: dict[str, dict[str, int]] = {}
        for result in qualification.read_trx(path):
            item = counts.setdefault(result["assembly"], {"passed": 0, "skipped": 0})
            item["passed" if result["outcome"] == "Passed" else "skipped"] += 1

        return counts


def recover(api, repository: str, document: dict, *, download=artifacts.content) -> tuple[dict, str | None]:
    """Return the evidence with the counts of every run, and why the sum was kept when they are unavailable."""
    if _complete(document):
        return document, None

    wanted = {entry["sha256"] for item in document["tests"] for entry in item["results"]}
    found: dict[tuple[str, str], dict] = {}
    problem = "a result file of the release run is no longer among its artifacts"
    try:
        # WHY: Historical counts can be recovered from any available attempt with the attested
        # digest. Skip expired archives here because the dashboard can retain the signed sum
        # if a file is missing. Release qualification requires the newest matching attempt.
        # https://docs.github.com/en/rest/actions/artifacts#download-an-artifact
        for artifact in artifacts.listed(api, repository, document["identity"]["runId"]):
            if artifact.get("expired") is not False:
                continue

            # WHY: The run also holds packages, coverage reports and the site; nothing more is downloaded once
            # every result file is found.
            if {digest for digest, _ in found} == wanted:
                break

            # WHY: An artifact that cannot be read may be one without result files; the others are still tried,
            # and the reason is reported only when a result file stays missing.
            try:
                with zipfile.ZipFile(io.BytesIO(download(repository, artifact))) as archive:
                    for name in archive.namelist():
                        if not name.endswith(".trx"):
                            continue

                        data = archive.read(name)
                        digest = hashlib.sha256(data).hexdigest()
                        if digest in wanted:
                            for assembly, counts in _counts(data).items():
                                found[(digest, assembly)] = {"run": artifact["name"], **counts}
            except (GitHubError, zipfile.BadZipFile, qualification.QualificationError, OSError,
                    subprocess.SubprocessError) as error:
                problem = str(error)

        recovered = _merge(document, found)
    except (GitHubError, coverage.CoverageError) as error:
        return document, str(error)

    return (recovered, None) if recovered is not None else (document, problem)
