"""Quality evidence: what the release qualification decided for one candidate, as one JSON document.

The document names the coverage evidence by its digest and repeats the test
and gate results of the qualification predicate, so the dashboard shows the
qualification's own results. The release qualification writes it.
"""

from __future__ import annotations

import re

from tools.coverage import coverage, evidence
from tools.coverage.evidence import require

KIND = "doka.quality-evidence"
COVERAGE_ASSET = "coverage-evidence.json"
QUALITY_ASSET = "quality-evidence.json"
ASSETS = (COVERAGE_ASSET, QUALITY_ASSET)
FIELDS = {"schemaVersion", "kind", "identity", "coverage", "tests", "gates", "regression"}
RESULT_FIELDS = {"file", "sha256", "run", "passed", "skipped"}
REGRESSION_FIELDS = {"baseline", "status", "lines", "branches", "assemblies", "problems", "reason"}
IDENTITY_FIELDS = {"repository", "repositoryId", "commit", "tree", "workflowRepository", "workflowCommit", "runId",
                   "runAttempt", "releaseVersion", "releaseLine", "qualificationOnly", "qualifiedAt"}
LINE = re.compile(r"refs/heads/[^\s]+\Z")
# WHY: A bound against reading a malformed or hostile file without limit; the document holds one entry per test
# project and gate.
MAX_BYTES = 16 * 1024 * 1024


def build(coverage_document: dict, coverage_sha256: str, *, release_line: str, qualification_only: bool,
          run_attempt: int, tests: list[dict], gates: list[dict], qualified_at: str, regression: dict) -> dict:
    """Return the quality evidence of a qualified candidate from its coverage evidence and its results."""
    measured = coverage_document["identity"]
    document = {
        "schemaVersion": 1, "kind": KIND,
        # WHY: The line and the attempt are the qualification's: the coverage gate measures before the line is
        # frozen, and a re-run qualifies in a later attempt than the gate measured in.
        "identity": {**{name: measured[name] for name in ("repository", "repositoryId", "commit", "tree",
                                                          "workflowRepository", "workflowCommit", "runId",
                                                          "releaseVersion")},
                     "runAttempt": run_attempt, "releaseLine": release_line,
                     "qualificationOnly": qualification_only, "qualifiedAt": qualified_at},
        "coverage": {"asset": COVERAGE_ASSET, "sha256": coverage_sha256,
                     "status": coverage_document["evaluation"]["status"]},
        "tests": [{"assembly": item["assembly"], "project": item["project"], "passed": item["passed"],
                   # WHY: The asset keeps the two fields every released reader accepts; a site build pinned to an
                   # earlier version reads the evidence of every release and stops at a field it does not know.
                   # The run and the counts of each file are in the attested qualification.
                   "skipped": item["skipped"], "results": [{"file": entry["file"], "sha256": entry["sha256"]}
                                                           for entry in item["trx"]]}
                  for item in tests],
        "gates": [{"name": gate["name"], "kind": gate["kind"]} for gate in gates],
        "regression": regression}
    check(document)
    return document


def check(document) -> None:
    """Validate a quality evidence document."""
    require(isinstance(document, dict) and set(document) == FIELDS
            and coverage.schema_version_one(document["schemaVersion"]) and document["kind"] == KIND,
            f"The document is not {KIND} with schemaVersion 1.")

    identity = document["identity"]
    require(isinstance(identity, dict) and set(identity) == IDENTITY_FIELDS,
            f"identity must contain exactly: {', '.join(sorted(IDENTITY_FIELDS))}.")

    for name in ("repository", "workflowRepository"):
        require(isinstance(identity[name], str) and evidence.REPOSITORY.fullmatch(identity[name]) is not None,
                f"identity.{name} must be owner/name.")

    for name in ("repositoryId", "runId"):
        require(isinstance(identity[name], str) and evidence.DECIMAL.fullmatch(identity[name]) is not None,
                f"identity.{name} must be a positive decimal number.")

    for name in ("commit", "tree", "workflowCommit"):
        require(isinstance(identity[name], str) and evidence.SHA1.fullmatch(identity[name]) is not None,
                f"identity.{name} must be a full Git object ID.")

    require(type(identity["runAttempt"]) is int and identity["runAttempt"] > 0,
            "identity.runAttempt must be positive.")
    require(isinstance(identity["releaseVersion"], str) and identity["releaseVersion"] != "",
            "identity.releaseVersion is missing.")
    require(isinstance(identity["releaseLine"], str) and LINE.fullmatch(identity["releaseLine"]) is not None,
            "identity.releaseLine must be a branch ref.")
    require(type(identity["qualificationOnly"]) is bool, "identity.qualificationOnly must be true or false.")
    require(isinstance(identity["qualifiedAt"], str) and evidence.TIME.fullmatch(identity["qualifiedAt"]) is not None,
            "identity.qualifiedAt must be a UTC time such as 2026-12-03T10:00:00Z.")

    measured = document["coverage"]

    # WHY: A qualified candidate has passed its gates, so its coverage evidence is the passed one; failed evidence
    # exists only as a diagnosis of a pull request or a failed run and is never bound to a release.
    require(isinstance(measured, dict) and set(measured) == {"asset", "sha256", "status"}
            and measured["asset"] == COVERAGE_ASSET and isinstance(measured["sha256"], str)
            and evidence.SHA256.fullmatch(measured["sha256"]) is not None and measured["status"] == "passed",
            "coverage must name passed coverage evidence by its digest.")

    tests = document["tests"]
    require(isinstance(tests, list) and tests, "tests must name at least one test project.")
    seen = set()

    for item in tests:
        require(isinstance(item, dict) and set(item) == {"assembly", "project", "passed", "skipped", "results"}
                and isinstance(item["assembly"], str) and item["assembly"] not in seen
                and isinstance(item["project"], str) and not item["project"].startswith("/")
                and ".." not in item["project"].split("/")
                and all(type(item[name]) is int and 0 <= item[name] <= evidence.MAX_COUNT
                        for name in ("passed", "skipped"))
                # WHY: The qualification refuses a test project without results (check_tests).
                and item["passed"] + item["skipped"] > 0 and isinstance(item["results"], list) and item["results"],
                "A test project entry is invalid or repeated.")
        seen.add(item["assembly"])

        for entry in item["results"]:
            require(isinstance(entry, dict) and set(entry) in ({"file", "sha256"}, RESULT_FIELDS)
                    and isinstance(entry["file"], str)
                    and "/" not in entry["file"] and isinstance(entry["sha256"], str)
                    and evidence.SHA256.fullmatch(entry["sha256"]) is not None,
                    f"A result file of {item['assembly']} is invalid.")
            # WHY: Evidence written before 0.8.5 names a result file without its run and counts; it stays valid.
            require(set(entry) != RESULT_FIELDS
                    or (isinstance(entry["run"], str) and entry["run"] and "/" not in entry["run"]
                        and all(type(entry[name]) is int and 0 <= entry[name] <= evidence.MAX_COUNT
                                for name in ("passed", "skipped"))
                        and entry["passed"] + entry["skipped"] > 0),
                    f"A result file of {item['assembly']} has an invalid run or count.")

        counted = [entry for entry in item["results"] if set(entry) == RESULT_FIELDS]
        require(not counted or (len(counted) == len(item["results"])
                                and all(sum(entry[name] for entry in counted) == item[name]
                                        for name in ("passed", "skipped"))),
                f"The result files of {item['assembly']} do not add up to its counts.")

    gates = document["gates"]
    require(isinstance(gates, list) and gates and all(
        isinstance(gate, dict) and set(gate) == {"name", "kind"} and isinstance(gate["name"], str)
        and gate["kind"] in ("protected-check", "candidate-produced") for gate in gates)
            and len({gate["name"] for gate in gates}) == len(gates), "gates is invalid.")


    regression = document["regression"]
    require(isinstance(regression, dict) and set(regression) == REGRESSION_FIELDS
            and regression["status"] in ("comparable", "changed-scope", "unavailable")
            and (regression["baseline"] is None) == (regression["status"] == "unavailable")
            and all(regression[name] is None or type(regression[name]) in (int, float)
                    for name in ("lines", "branches"))
            and isinstance(regression["assemblies"], list) and isinstance(regression["problems"], list)
            # WHY: A qualified candidate has passed the regression threshold, as it has passed its gates.
            and not regression["problems"]
            and (regression["reason"] is None or isinstance(regression["reason"], str)),
            "regression is invalid.")


def parse(data: bytes) -> dict:
    """Parse and validate quality evidence bytes and require that they are in the canonical form."""
    document = coverage.decode(data, "The quality evidence", limit=MAX_BYTES)
    check(document)
    require(evidence.serialize(document) == data, "The quality evidence is not in its canonical form.")
    return document

