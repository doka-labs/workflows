"""Coverage evidence: the measurement and the evaluation of one coverage gate run as one JSON document.

The document holds what the gate measured and decided, so a later reader shows
the gate's result instead of computing its own. It is written by the gate
(`coverage.py --evidence-out`) and read by the release qualification and the
quality dashboard.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from tools.coverage import coverage
from tools.coverage.coverage import CoverageError, Line

KIND = "doka.coverage-evidence"
# WHY: The merge rule of read_reports, named so a reader never adds up measurements merged by another rule: a line
# is covered when any report executed it, and its branch counters are the maxima over the reports.
AGGREGATION = "conservative-branch-max-v1"
# WHY: The rule that assigns measured classes to a critical class (coverage.in_class). Evidence written before the
# rule existed has no such field and counted only the lines under the class's own name. A published release keeps
# its evidence, so a reader replays each document with the rule it was measured by. The field is separate from
# aggregation because the assembly counters, which releases are compared by, are the same under both rules.
CRITICAL_CLASSES = "with-generated-classes-v1"
CONTEXTS = ("pull-request", "branch", "release-candidate")
FIELDS = {"schemaVersion", "kind", "identity", "measurement", "policy", "sources", "assemblies", "evaluation",
          "patch"}
PATCH_FIELDS = {"base", "status", "lines", "branches", "files", "minimumLinePercent", "minimumBranchPercent",
                "problems"}
IDENTITY_FIELDS = {"repository", "repositoryId", "commit", "tree", "workflowRepository", "workflowCommit", "runId",
                   "runAttempt", "context", "releaseVersion", "measuredAt"}
FINDING_FIELDS = {"code", "assembly", "class", "status", "lines", "branches", "minimumLinePercent",
                  "minimumBranchPercent", "problems"}
CODES = ("COVERAGE_ASSEMBLY_THRESHOLD", "COVERAGE_CLASS_THRESHOLD")
SHA1 = re.compile(r"[0-9a-f]{40}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
DECIMAL = re.compile(r"[1-9][0-9]*\Z")
TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
# WHY: JavaScript reads JSON numbers as doubles, which hold whole numbers exactly up to 2^53 - 1; the dashboard
# reads these counters in a browser.
# https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects/Number/MAX_SAFE_INTEGER
MAX_COUNT = 2 ** 53 - 1
# WHY: A bound against reading a malformed or hostile file without limit; a starting value until the evidence of a
# product has been measured.
MAX_BYTES = 256 * 1024 * 1024


def require(condition: bool, message: str) -> None:
    """Raise the evidence error with the message when the condition does not hold."""
    if not condition:
        raise CoverageError(message)


def _git(root: Path, *arguments: str, run=subprocess.run) -> bytes:
    """Run git in the measured checkout and return its output."""
    completed = run(["git", "-C", str(root), *arguments], capture_output=True, timeout=120, check=False)
    require(completed.returncode == 0, f"git {arguments[0]} failed in the measured checkout.")
    return completed.stdout


def tracked_files(root: Path, *, run=subprocess.run) -> dict[str, str]:
    """Return the blob ID of every regular file of the checked-out commit by its path."""
    # WHY: "Using -z the filename is output verbatim and the line is terminated by a NUL byte", so a path with
    # spaces or non-ASCII characters stays whole; the default format is
    # "%(objectmode) %(objecttype) %(objectname)%x09%(path)". Modes 100644 and 100755 are regular files; a symbolic
    # link (120000) or a submodule (160000) is never followed.
    # https://git-scm.com/docs/git-ls-tree#_output_format
    files = {}
    for entry in _git(root, "ls-tree", "-r", "-z", "HEAD", run=run).split(b"\0"):
        if not entry:
            continue

        header, _, path = entry.partition(b"\t")
        mode, kind, blob = header.decode("ascii").split(" ")
        if kind == "blob" and mode in ("100644", "100755"):
            # WHY: The document is ASCII JSON of text; a path that is not UTF-8 has no text form, so its file
            # stays unresolved instead of being named with replacement characters.
            try:
                files[path.decode("utf-8")] = blob
            except UnicodeDecodeError:
                continue

    return files


def identity(root: Path, context: str, release_version: str | None, measured_at: float, *,
             environment: dict | None = None, run=subprocess.run) -> dict:
    """Return the identity of this measurement from the checkout and the workflow run."""
    values = os.environ if environment is None else environment
    require(context in CONTEXTS, f"The context must be one of: {', '.join(CONTEXTS)}.")
    require((context == "release-candidate") == (release_version is not None),
            "A release-candidate measurement names its version, and no other measurement does.")
    # WHY: The commit and the tree are read from the checkout the reports measured, not taken from the event: for a
    # pull request the run tests "the merge commit on the merge branch", not the head of the pull request.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request
    commit = _git(root, "rev-parse", "HEAD", run=run).decode("ascii").strip()
    tree = _git(root, "rev-parse", "HEAD^{tree}", run=run).decode("ascii").strip()
    # WHY: GITHUB_REPOSITORY_ID stays the same when a repository is renamed or transferred, so a reader does not
    # mistake another repository of the same name for this one. GITHUB_RUN_ID is unique within a repository and
    # GITHUB_RUN_ATTEMPT counts its re-runs from 1.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/variables
    result = {
        "repository": values.get("GITHUB_REPOSITORY", ""), "repositoryId": values.get("GITHUB_REPOSITORY_ID", ""),
        "commit": commit, "tree": tree,
        # WHY: The workflow passes the repository and the commit of the reusable workflow that runs this tool
        # (job.workflow_repository, job.workflow_sha), the same values its tool checkout uses.
        # https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#job-context
        "workflowRepository": values.get("EVIDENCE_WORKFLOW_REPOSITORY", ""),
        "workflowCommit": values.get("EVIDENCE_WORKFLOW_SHA", ""),
        "runId": values.get("GITHUB_RUN_ID", ""), "runAttempt": values.get("GITHUB_RUN_ATTEMPT", ""),
        "context": context, "releaseVersion": release_version,
        "measuredAt": datetime.datetime.fromtimestamp(int(measured_at), datetime.timezone.utc)
        .strftime("%Y-%m-%dT%H:%M:%SZ")}
    require(DECIMAL.fullmatch(result["runAttempt"]) is not None, "GITHUB_RUN_ATTEMPT is missing.")
    result["runAttempt"] = int(result["runAttempt"])
    _check_identity(result)
    return result


def _check_identity(value) -> None:
    """Validate the identity of an evidence document."""
    require(isinstance(value, dict) and set(value) == IDENTITY_FIELDS,
            f"identity must contain exactly: {', '.join(sorted(IDENTITY_FIELDS))}.")
    for name in ("repository", "workflowRepository"):
        require(isinstance(value[name], str) and REPOSITORY.fullmatch(value[name]) is not None,
                f"identity.{name} must be owner/name.")

    for name in ("repositoryId", "runId"):
        require(isinstance(value[name], str) and DECIMAL.fullmatch(value[name]) is not None,
                f"identity.{name} must be a positive decimal number.")

    for name in ("commit", "tree", "workflowCommit"):
        require(isinstance(value[name], str) and SHA1.fullmatch(value[name]) is not None,
                f"identity.{name} must be a full Git object ID.")

    require(type(value["runAttempt"]) is int and value["runAttempt"] > 0, "identity.runAttempt must be positive.")
    require(value["context"] in CONTEXTS, "identity.context is unknown.")
    version = value["releaseVersion"]
    require(version is None or isinstance(version, str) and version != "", "identity.releaseVersion is invalid.")
    require((value["context"] == "release-candidate") == (version is not None),
            "identity.releaseVersion belongs to a release-candidate measurement only.")
    require(isinstance(value["measuredAt"], str) and TIME.fullmatch(value["measuredAt"]) is not None,
            "identity.measuredAt must be a UTC time such as 2026-12-03T10:00:00Z.")


def build(merged: dict[str, dict[tuple[str, str, int], Line]], policy: dict, shipped: list[str], result: dict,
          inventory: list[dict], *, root: Path, context: str, release_version: str | None, measured_at: float,
          policy_bytes: bytes, patch: dict | None = None, environment: dict | None = None,
          run=subprocess.run) -> dict:
    """Return the evidence document of one evaluated measurement."""
    files = tracked_files(root, run=run)
    names = [entry["name"] for entry in policy["assemblies"]]
    # WHY: A source that is not a regular file of the measured commit (a generated file, a SourceLink URL, a path
    # outside the checkout) keeps its lines under an ID of its own, without the path a runner reported: the
    # evidence is published, and such a path can name a directory of the build machine.
    keys = sorted({source for name in names for source, _, _ in merged.get(name, {})})
    sources = {key: {"id": f"s{index}", "status": "resolved" if key in files else "unresolved",
                     "path": key if key in files else None, "blob": files.get(key)}
               for index, key in enumerate(keys, start=1)}
    assemblies = []
    for name in sorted(names):
        classes: dict[str, dict[str, list[dict]]] = {}
        for (source, class_name, number), line in sorted(merged.get(name, {}).items()):
            classes.setdefault(class_name, {}).setdefault(sources[source]["id"], []).append(
                {"number": number, "covered": line.covered, "coveredBranches": line.covered_branches,
                 "totalBranches": line.total_branches})

        assemblies.append({"name": name, "classes": [
            {"name": class_name, "files": [{"sourceId": source, "lines": lines}
                                           for source, lines in sorted(by_source.items())]}
            for class_name, by_source in sorted(classes.items())]})

    document = {
        "schemaVersion": 1, "kind": KIND,
        "identity": identity(root, context, release_version, measured_at, environment=environment, run=run),
        "measurement": {"aggregation": AGGREGATION, "scope": "policy-assemblies",
                        "criticalClasses": CRITICAL_CLASSES,
                        "reports": sorted(inventory, key=lambda item: item["file"])},
        # WHY: sha256 names the policy file of the measured checkout; snapshot is the policy the gate enforced,
        # including the higher numeric floors and retained entries on a PR (coverage.protect and coverage.retain).
        "policy": {"sha256": hashlib.sha256(policy_bytes).hexdigest(), "snapshot": policy,
                   "shippedAssemblies": sorted(shipped)},
        "sources": sorted(sources.values(), key=lambda item: int(item["id"][1:])),
        "assemblies": assemblies,
        # WHY: The status is the gate's result, so a missed patch threshold fails it like a missed floor.
        "evaluation": {"status": "failed" if result["status"] == "failed" or patch and patch["problems"]
                       else "passed", "findings": result["findings"]},
        "patch": patch}
    check(document)
    return document


def serialize(document: dict) -> bytes:
    """Return the bytes of an evidence document: sorted names, no insignificant space, one final line feed."""
    # WHY: The digest of these bytes is attested and compared at every later step, so equal documents must give
    # equal bytes; sort_keys and fixed separators make the output a function of the content alone.
    # https://docs.python.org/3/library/json.html#json.dumps
    return (json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("ascii")


def write(path: Path, document: dict) -> str:
    """Write the evidence document and return its SHA-256."""
    data = serialize(document)
    path.parent.mkdir(parents=True, exist_ok=True)
    # WHY: os.replace is atomic on POSIX, so a failed run never leaves a partly written file under the final
    # name that a later step could take for evidence. https://docs.python.org/3/library/os.html#os.replace
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as stream:
        stream.write(data)

    os.replace(stream.name, path)
    return hashlib.sha256(data).hexdigest()


def counts_generated(document: dict) -> bool:
    """Return whether the critical classes of an evidence document include their compiler-generated classes."""
    return "criticalClasses" in document["measurement"]


def _counter(value, label: str) -> dict:
    """Validate a covered/total counter."""
    require(isinstance(value, dict) and set(value) == {"covered", "total"}
            and all(type(value[name]) is int for name in value)
            and 0 <= value["covered"] <= value["total"] <= MAX_COUNT, f"{label} is not a covered/total counter.")
    return value


def check(document) -> None:
    """Validate an evidence document, including that its findings agree with its lines."""
    require(isinstance(document, dict) and set(document) == FIELDS
            and coverage.schema_version_one(document["schemaVersion"]) and document["kind"] == KIND,
            f"The document is not {KIND} with schemaVersion 1.")
    _check_identity(document["identity"])

    measurement = document["measurement"]
    require(isinstance(measurement, dict)
            and set(measurement) - {"criticalClasses"} == {"aggregation", "scope", "reports"}
            and measurement["aggregation"] == AGGREGATION and measurement["scope"] == "policy-assemblies"
            and measurement.get("criticalClasses", CRITICAL_CLASSES) == CRITICAL_CLASSES,
            "measurement names an unknown aggregation, scope or critical class rule.")
    reports = measurement["reports"]
    require(isinstance(reports, list) and reports and all(
        isinstance(item, dict) and set(item) == {"file", "sha256"} and isinstance(item["file"], str)
        and isinstance(item["sha256"], str) and SHA256.fullmatch(item["sha256"]) is not None for item in reports)
            and len({item["file"] for item in reports}) == len(reports), "measurement.reports is invalid.")

    policy = document["policy"]
    require(isinstance(policy, dict) and set(policy) == {"sha256", "snapshot", "shippedAssemblies"}
            and isinstance(policy["sha256"], str) and SHA256.fullmatch(policy["sha256"]) is not None
            and isinstance(policy["shippedAssemblies"], list)
            and all(isinstance(name, str) for name in policy["shippedAssemblies"]), "policy is invalid.")
    snapshot = coverage.parse_policy(json.dumps(policy["snapshot"]), "policy.snapshot")

    sources = document["sources"]
    require(isinstance(sources, list), "sources must be an array.")
    known = set()

    for item in sources:
        require(isinstance(item, dict) and set(item) == {"id", "status", "path", "blob"}
                and isinstance(item["id"], str) and item["id"] not in known, "A source is invalid or repeated.")
        resolved = item["status"] == "resolved"
        require(item["status"] in ("resolved", "unresolved")
                and (isinstance(item["path"], str) and isinstance(item["blob"], str)
                     and SHA1.fullmatch(item["blob"]) is not None and not item["path"].startswith("/")
                     and ".." not in item["path"].split("/") if resolved
                     else item["path"] is None and item["blob"] is None),
                f"Source {item['id']} does not name a file of the commit.")
        known.add(item["id"])

    measured = _measured(document["assemblies"], known)
    require(sorted(measured) == sorted(entry["name"] for entry in snapshot["assemblies"]),
            "assemblies must be exactly the policy's assemblies.")

    evaluation = document["evaluation"]
    require(isinstance(evaluation, dict) and set(evaluation) == {"status", "findings"}
            and evaluation["status"] in ("passed", "failed") and isinstance(evaluation["findings"], list),
            "evaluation is invalid.")

    # WHY: Matching counters and an empty problems list alone would let a missed floor pass. Replay the gate
    # against the recorded policy, preserving historical diagnostics even if their wording has since changed.
    # https://github.com/doka-labs/workflows/blob/v0.10.1/tools/coverage/coverage.py#L407-L445
    expected = coverage.evaluate(measured, snapshot, policy["shippedAssemblies"],
                                 generated=counts_generated(document))["findings"]
    require(len(evaluation["findings"]) == len(expected), "evaluation needs one finding per policy entry.")

    for item, entry in zip(evaluation["findings"], expected):
        label = entry["class"] or entry["assembly"]
        require(isinstance(item, dict) and set(item) == FINDING_FIELDS and item["code"] == entry["code"]
                and item["assembly"] == entry["assembly"] and item["class"] == entry["class"]
                and item["status"] in ("passed", "failed") and isinstance(item["problems"], list)
                and all(isinstance(problem, str) for problem in item["problems"])
                and (item["status"] == "failed") == bool(item["problems"])
                and item["minimumLinePercent"] == entry["minimumLinePercent"]
                and item["minimumBranchPercent"] == entry["minimumBranchPercent"],
                f"The finding of {label} does not belong to its policy entry.")

        require(_counter(item["lines"], "lines") == entry["lines"]
                and _counter(item["branches"], "branches") == entry["branches"],
                f"The finding of {label} differs from the measured lines.")
        require(item["status"] == entry["status"], f"The status of {label} differs from the gate.")

    changed = document["patch"]
    _check_patch(changed, document["identity"]["context"], {item["path"] for item in sources if item["path"]})
    require((evaluation["status"] == "failed")
            == (any(item["status"] == "failed" for item in evaluation["findings"])
                or bool(changed and changed["problems"])), "evaluation.status differs from its findings.")


def _check_patch(value, context: str, paths: set[str]) -> None:
    """Validate the patch measurement of a pull request; any other measurement has none."""
    if value is None:
        return

    require(context == "pull-request", "Only the measurement of a pull request has a patch measurement.")
    require(isinstance(value, dict) and set(value) == PATCH_FIELDS and isinstance(value["base"], str)
            and SHA1.fullmatch(value["base"]) is not None
            and value["status"] in ("measured", "partial", "not-applicable") and isinstance(value["files"], list)
            and isinstance(value["problems"], list) and all(isinstance(item, str) for item in value["problems"]),
            "patch is invalid.")
    for name in ("minimumLinePercent", "minimumBranchPercent"):
        require(value[name] is None or type(value[name]) in (int, float), f"patch.{name} is invalid.")

    total_lines, total_branches = _counter(value["lines"], "patch.lines"), _counter(value["branches"],
                                                                                   "patch.branches")
    lines = branches = covered_lines = covered_branches = 0
    seen = set()
    for item in value["files"]:
        require(isinstance(item, dict) and set(item) == {"path", "lines", "branches"} and item["path"] in paths
                and item["path"] not in seen, "A patch file is not a source of this measurement or is repeated.")
        seen.add(item["path"])
        measured, branched = _counter(item["lines"], "patch file lines"), _counter(item["branches"],
                                                                                 "patch file branches")
        lines, covered_lines = lines + measured["total"], covered_lines + measured["covered"]
        branches, covered_branches = branches + branched["total"], covered_branches + branched["covered"]

    require((total_lines, total_branches) == ({"covered": covered_lines, "total": lines},
                                              {"covered": covered_branches, "total": branches}),
            "The patch totals differ from the patch files.")
    # WHY: Only a complete measurement with instrumented lines is held to the threshold (patch.measure).
    require(not value["problems"] or value["status"] == "measured", "Only a measured patch can miss its threshold.")


def _measured(assemblies, known: set[str]) -> dict[str, dict[tuple[str, str, int], Line]]:
    """Reconstruct the gate's merged lines, using source IDs even for unresolved files."""
    require(isinstance(assemblies, list), "assemblies must be an array.")
    measured: dict[str, dict[tuple[str, str, int], Line]] = {}

    for assembly in assemblies:
        require(isinstance(assembly, dict) and set(assembly) == {"name", "classes"}
                and isinstance(assembly["name"], str) and assembly["name"] not in measured
                and isinstance(assembly["classes"], list), "An assembly is invalid or repeated.")
        lines = measured.setdefault(assembly["name"], {})
        classes = set()

        for entry in assembly["classes"]:
            require(isinstance(entry, dict) and set(entry) == {"name", "files"} and isinstance(entry["name"], str)
                    and entry["name"] not in classes and isinstance(entry["files"], list),
                    f"A class of {assembly['name']} is invalid or repeated.")
            classes.add(entry["name"])
            files = set()

            for file in entry["files"]:
                require(isinstance(file, dict) and set(file) == {"sourceId", "lines"}
                        and file["sourceId"] in known and file["sourceId"] not in files
                        and isinstance(file["lines"], list) and file["lines"],
                        f"A file of {entry['name']} is invalid or repeated.")
                files.add(file["sourceId"])

                for line in file["lines"]:
                    require(isinstance(line, dict)
                            and set(line) == {"number", "covered", "coveredBranches", "totalBranches"}
                            and type(line["number"]) is int and 0 < line["number"] <= MAX_COUNT
                            and type(line["covered"]) is bool
                            and type(line["coveredBranches"]) is int and type(line["totalBranches"]) is int
                            and 0 <= line["coveredBranches"] <= line["totalBranches"] <= MAX_COUNT,
                            f"A line of {entry['name']} is invalid or repeated.")

                    key = (file["sourceId"], entry["name"], line["number"])
                    require(key not in lines, f"A line of {entry['name']} is invalid or repeated.")
                    lines[key] = Line(line["covered"], line["coveredBranches"], line["totalBranches"])

    return measured


def parse(data: bytes) -> dict:
    """Parse and validate evidence bytes and require that they are in the canonical form."""
    document = coverage.decode(data, "The coverage evidence", limit=MAX_BYTES)
    check(document)
    # WHY: Only the canonical bytes are attested; a document with other spacing or name order has another digest
    # and is another file, so it is refused instead of being read as the attested one.
    require(serialize(document) == data, "The coverage evidence is not in its canonical form.")
    return document
