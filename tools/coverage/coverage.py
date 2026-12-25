"""Coverage gate: merge Cobertura reports and enforce per-assembly and per-class thresholds.

The union of the gates of MySql (eng/tools/.../CoverageGate), SafeMigrations
(eng/verify-coverage.py) and NestedSet (eng/verify-coverage.py). The policy is
`.github/coverage-policy.json` in the product repository. A pull request must
meet both the existing and proposed numeric floors for each retained entry.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import ntpath
import posixpath
import re
import sys
import time
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass
from pathlib import Path

POLICY_PATH = ".github/coverage-policy.json"
# WHY: A policy is a few KiB; the bound keeps a malformed or hostile file from being read without limit, as for the
# release policy.
MAX_POLICY_BYTES = 1024 * 1024
POLICY_FIELDS = {"schemaVersion", "evidenceMaxAgeSeconds", "assemblies", "criticalClasses", "patch", "regression"}
# WHY: The fields a policy had before patch and regression existed. A base branch can still carry that form while
# the pull request that adds the two blocks is open, so only these are required there (base_thresholds).
BASE_FIELDS = {"schemaVersion", "evidenceMaxAgeSeconds", "assemblies", "criticalClasses"}
ASSEMBLY_FIELDS = {"name", "minimumLinePercent", "minimumBranchPercent"}
CLASS_FIELDS = {"assembly", "name", "minimumLinePercent", "minimumBranchPercent"}
PATCH_FIELDS = {"minimumLinePercent", "minimumBranchPercent"}
REGRESSION_FIELDS = {"maximumLineDropPercentagePoints", "maximumBranchDropPercentagePoints"}
CONDITION = re.compile(r"\((\d+)/(\d+)\)")
# WHY: A report timestamp more than five minutes in the future is invalid (MySql's FreshnessErrors).
FUTURE_TOLERANCE_SECONDS = 300
# WHY: coverlet.MTP 10.1.1 names its report coverage.cobertura.<timestamp>.xml, after an optional
# --coverlet-file-prefix (measured: coverage.cobertura.261126103325198.xml,
# integration-mariadb.coverage.cobertura.261126132205055.xml); coverlet.collector and Microsoft.CodeCoverage end in
# .cobertura.xml. Both forms are read so no caller has to rename a report.
# https://github.com/coverlet-coverage/coverlet
REPORT_NAME = re.compile(r".+\.cobertura(?:\.[0-9]+)?\.xml")


class CoverageError(RuntimeError):
    """The policy or a report is invalid, or a threshold is not met."""


@dataclass
class Line:
    covered: bool = False
    covered_branches: int = 0
    total_branches: int = 0


def _threshold(entry: dict, fields: set[str], label: str) -> None:
    """Validate one threshold entry: percentages, and a branch floor that is null or above zero."""
    if not isinstance(entry, dict) or set(entry) != fields:
        raise CoverageError(f"{label} must contain exactly: {', '.join(sorted(fields))}.")

    line = entry["minimumLinePercent"]
    branch = entry["minimumBranchPercent"]
    if type(line) not in (int, float) or not 0 < line <= 100:
        raise CoverageError(f"{label} minimumLinePercent must be above 0 and at most 100.")

    # WHY: null declares a branch-free surface; a floor of 0 would accept untested branches (MySql's rule).
    if branch is not None and (type(branch) not in (int, float) or not 0 < branch <= 100):
        raise CoverageError(f"{label} minimumBranchPercent must be null or above 0 and at most 100.")


def _block(entry, fields: set[str], label: str, *, lowest_allowed: bool) -> None:
    """Validate a patch or regression block: null, or exactly its numeric fields."""
    # WHY: null declares that the value is only reported, as evidenceMaxAgeSeconds null declares no age check. Inside
    # a block every field is a number, so null never has a second meaning next to the branch floor's.
    if entry is None:
        return

    if not isinstance(entry, dict) or set(entry) != fields:
        raise CoverageError(f"{label} must be null or contain exactly: {', '.join(sorted(fields))}.")

    for name in sorted(fields):
        value = entry[name]
        # WHY: A patch floor of 0 would accept untested changes, as for the assembly floors; a permitted drop of 0
        # percentage points is meaningful: it forbids any regression.
        if type(value) not in (int, float) or not (0 <= value <= 100 if lowest_allowed else 0 < value <= 100):
            bounds = "from 0 to 100" if lowest_allowed else "above 0 and at most 100"
            raise CoverageError(f"{label} {name} must be {bounds}.")


def _entries(policy: dict) -> None:
    """Validate the age bound, the assembly thresholds and the critical classes of a policy or a base policy."""
    age = policy["evidenceMaxAgeSeconds"]
    if age is not None and (type(age) is not int or age <= 0):
        raise CoverageError("evidenceMaxAgeSeconds must be null or a positive integer.")

    if not isinstance(policy["assemblies"], list) or not isinstance(policy["criticalClasses"], list):
        raise CoverageError("assemblies and criticalClasses must be arrays.")

    names = []
    for entry in policy["assemblies"]:
        _threshold(entry, ASSEMBLY_FIELDS, "An assembly threshold")
        names.append(entry["name"])

    if not names or len(names) != len(set(names)):
        raise CoverageError("The policy needs distinct assembly thresholds.")

    classes = []
    for entry in policy["criticalClasses"]:
        _threshold(entry, CLASS_FIELDS, "A critical class threshold")
        classes.append((entry["assembly"], entry["name"]))

    if len(classes) != len(set(classes)) or any(assembly not in names for assembly, _ in classes):
        raise CoverageError("Critical classes must be distinct and belong to a policy assembly.")


def decode(data: bytes | str, label: str, *, limit: int = MAX_POLICY_BYTES):
    """Decode JSON of bounded size, by default a policy of at most 1 MiB, and reject duplicate names."""
    if len(data) > limit:
        raise CoverageError(f"{label} exceeds {limit // (1024 * 1024)} MiB.")

    # WHY: json.loads keeps the last of two equal names, so a second "assemblies" would silently replace the
    # reviewed one; the release policy and the candidate manifest reject duplicates for the same reason.
    # https://docs.python.org/3/library/json.html#json.loads
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise CoverageError(f"{label} repeats the name {key}.")

            result[key] = value

        return result

    try:
        return json.loads(data, object_pairs_hook=unique)
    except ValueError as error:
        raise CoverageError(f"{label} is not valid JSON.") from error


def schema_version_one(value) -> bool:
    """Recognize the integer version shared by coverage and dashboard documents."""
    # WHY: Both true and 1.0 compare equal to 1 after JSON decoding. Even isinstance(value, int) accepts bool.
    # https://docs.python.org/3/library/stdtypes.html#numeric-types-int-float-complex
    # https://docs.python.org/3/library/stdtypes.html#boolean-type-bool
    return type(value) is int and value == 1


def parse_policy(data: bytes | str, label: str = "coverage-policy.json") -> dict:
    """Parse and validate a complete coverage policy."""
    policy = decode(data, label)

    if (not isinstance(policy, dict) or set(policy) != POLICY_FIELDS
            or not schema_version_one(policy["schemaVersion"])):
        raise CoverageError(f"{label} must use schemaVersion 1 with exactly: {', '.join(sorted(POLICY_FIELDS))}.")

    _entries(policy)
    _block(policy["patch"], PATCH_FIELDS, "patch", lowest_allowed=False)
    _block(policy["regression"], REGRESSION_FIELDS, "regression", lowest_allowed=True)

    return policy


def load_policy(path: Path) -> dict:
    """Read and validate the coverage policy."""
    try:
        data = path.read_bytes()
    except OSError as error:
        raise CoverageError(f"Cannot read {path.name}.") from error

    return parse_policy(data, path.name)


def base_thresholds(data: bytes | str) -> dict:
    """Parse the thresholds of the base branch's policy that hold for a pull request into that branch."""
    # WHY: A pull request check reads the base branch so that the change under review cannot lower the thresholds it
    # is held to. Only the fields this check relies on are validated: the base branch still carries the policy of
    # the previous workflows version while the pull request that updates the policy to a new schema is open, and a
    # complete validation would reject that pull request in its own checks (the release policy check of 0.7.0 did,
    # see parse_pull_request_authority in tools/release_lines/policy.py).
    label = "The coverage policy of the base branch"
    policy = decode(data, label)

    if (not isinstance(policy, dict) or not set(policy) >= BASE_FIELDS
            or not schema_version_one(policy["schemaVersion"])):
        raise CoverageError(f"{label} must use schemaVersion 1 with: {', '.join(sorted(BASE_FIELDS))}.")

    _entries(policy)
    base = {name: copy.deepcopy(policy[name]) for name in ("evidenceMaxAgeSeconds", "assemblies", "criticalClasses")}

    if "patch" in policy:
        _block(policy["patch"], PATCH_FIELDS, "patch", lowest_allowed=False)
        base["patch"] = copy.deepcopy(policy["patch"])

    return base


def protect(policy: dict, base: dict | None) -> dict:
    """Protect numeric floors and check the proposed branch structure of assemblies and critical classes."""
    # WHY: The first policy itself arrives through a pull request, as the first release policy does (check_pr_base
    # in tools/release_lines/policy.py); without a policy on the base branch there is nothing to hold it to.
    if base is None:
        return policy

    # WHY: The entries are the pull request's, so a change that adds a package or deletes a project can pass its own
    # check (package-check.yml of 0.7.0 used the packages of main and such a pull request could never pass). The
    # regression block is read only by the release run of a merged commit.
    result = copy.deepcopy(policy)
    result["evidenceMaxAgeSeconds"] = base["evidenceMaxAgeSeconds"]

    assemblies = {entry["name"]: entry for entry in base["assemblies"]}
    classes = {(entry["assembly"], entry["name"]): entry for entry in base["criticalClasses"]}
    held = [(entry, assemblies.get(entry["name"])) for entry in result["assemblies"]]
    held += [(entry, classes.get((entry["assembly"], entry["name"]))) for entry in result["criticalClasses"]]

    for entry, previous in held:
        if previous is None:
            continue

        # WHY: A lower floor must not approve its own change. Ignoring a higher one would let the same
        # measurement pass the pull request and fail immediately after merge. See BranchFloorTransitionTests.
        entry["minimumLinePercent"] = max(previous["minimumLinePercent"], entry["minimumLinePercent"])

        # WHY: null declares that there are no branches. Keep the proposed declaration when either side
        # is null so measure() checks the first branches (Scim.Sqlite) or the removal of the last one.
        # Replacing a proposed null with the old number would hide even fully covered generated branches.
        # https://github.com/doka-labs/Doka.Scim/pull/3
        # https://github.com/doka-labs/Doka.EntityFrameworkCore.Graph/releases/download/v10.0.0/coverage-evidence.json
        before, proposed = previous["minimumBranchPercent"], entry["minimumBranchPercent"]
        if before is not None and proposed is not None:
            entry["minimumBranchPercent"] = max(before, proposed)

    if "patch" in base:
        result["patch"] = copy.deepcopy(base["patch"])

    return result


def in_class(measured: str, name: str, *, generated: bool = True) -> bool:
    """Return whether a class of the reports is the named class or, with generated, compiled from its code."""
    # WHY: The compiler moves the body of an async method or an iterator into a nested class of its own, which the
    # reports list as Calc/<LaterAsync>d__2 (coverlet) or Calc.<LaterAsync>d__2 (Microsoft.CodeCoverage). Without
    # them a critical class passes its floor while its async code is untested. "<" cannot occur in a C# identifier,
    # so neither a nested class of the source nor its own generated classes match.
    # https://learn.microsoft.com/dotnet/csharp/language-reference/language-specification/lexical-structure
    return measured == name or generated and measured.startswith((f"{name}/<", f"{name}.<"))


def retain(policy: dict, base: dict | None, merged: dict[str, dict[tuple[str, str, int], Line]]) -> dict:
    """Return the policy with every entry of the base branch that the pull request dropped but still measures."""
    if base is None:
        return policy

    # WHY: Dropping the policy entry of code that still exists would remove its floor in the pull request's own
    # check. An entry of the base branch therefore stays in force while the reports still measure its assembly or
    # class; it can go once the code is gone, so deleting a project still passes.
    result = copy.deepcopy(policy)
    names = {entry["name"] for entry in result["assemblies"]}
    for entry in base["assemblies"]:
        if entry["name"] not in names and merged.get(entry["name"]):
            result["assemblies"].append(copy.deepcopy(entry))
            names.add(entry["name"])

    classes = {(entry["assembly"], entry["name"]) for entry in result["criticalClasses"]}
    for entry in base["criticalClasses"]:
        measured = any(in_class(name, entry["name"]) for _, name, _ in merged.get(entry["assembly"], {}))
        if (entry["assembly"], entry["name"]) not in classes and entry["assembly"] in names and measured:
            result["criticalClasses"].append(copy.deepcopy(entry))

    return result


def class_lines(merged: dict[str, dict[tuple[str, str, int], Line]], entry: dict, *,
                generated: bool = True) -> list[Line]:
    """Return the measured lines that count toward a critical class."""
    return [line for (_, name, _), line in merged.get(entry["assembly"], {}).items()
            if in_class(name, entry["name"], generated=generated)]


def read_base_policy(api, repository: str, base_ref: str) -> dict | None:
    """Read the coverage policy at the head of the protected base branch; None when the branch has none."""
    # WHY: The checkout of a pull request is the change under review. The base branch is read through the API at
    # its exact head commit, and it must be protected, as for the release policy on main.
    from tools.release_lines import coordinator
    from tools.release_lines.github import GitHubError

    try:
        commit = coordinator.protected_head(api, repository, base_ref)
        try:
            raw = coordinator.read_source(api, repository, POLICY_PATH, commit)
        except GitHubError as error:
            if error.code == "github_http_error" and error.http_status == 404:
                return None

            raise
    except GitHubError as error:
        raise CoverageError(f"Cannot read the coverage policy of {base_ref}: {error}") from error

    return base_thresholds(raw)


def source_key(filename: str, source_root: str, checkout_roots: tuple[str, ...]) -> str:
    """Join a report path and remove only an explicitly identified checkout prefix."""
    filename = filename.replace("\\", "/")
    # WHY: Coverlet writes a file path relative to its common source directory when one exists; SourceLink can
    # instead supply a URL. Absolute filenames already identify their location and do not inherit <source>.
    # https://github.com/coverlet-coverage/coverlet/blob/master/src/coverlet.core/Reporters/CoberturaReporter.cs
    if "://" in filename:
        return filename

    if not posixpath.isabs(filename) and not ntpath.isabs(filename):
        filename = posixpath.join(source_root.replace("\\", "/"), filename)

    normalized = posixpath.normpath(filename)
    for root in checkout_roots:
        if normalized.startswith(root):
            return normalized[len(root):]

    return normalized


def _integer(value: str | None, report: Path, name: str, *, minimum: int) -> int:
    """Return a whole-number report attribute, or fail with the report and the attribute."""
    # WHY: int() raises ValueError for other text, which ended the gate with a traceback instead of a diagnosis.
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = None

    if number is None or number < minimum:
        raise CoverageError(f"{report.name} has an invalid {name} value.")

    return number


def read_reports(directory: Path, policy: dict, now: float, *, checkout_roots: tuple[str, ...] = (),
                 inventory: list[dict] | None = None) -> dict[str, dict[tuple[str, str, int], Line]]:
    """Merge every report line by assembly, source, class and line number; name each report in the inventory."""
    reports = sorted(path for path in directory.rglob("*.xml") if REPORT_NAME.fullmatch(path.name))
    if not reports:
        raise CoverageError(f"No Cobertura reports below {directory}.")

    prefixes = set()
    for value in checkout_roots:
        root = posixpath.normpath(value.replace("\\", "/"))
        if not posixpath.isabs(root) and not ntpath.isabs(root):
            raise CoverageError(f"Checkout root '{value}' must be an absolute path.")

        prefixes.add(root.rstrip("/") + "/")

    ordered_prefixes = tuple(sorted(prefixes, key=len, reverse=True))

    merged: dict[str, dict[tuple[str, str, int], Line]] = {}
    for report in reports:
        try:
            data = report.read_bytes()
            root = ElementTree.fromstring(data)
        except (OSError, ElementTree.ParseError) as error:
            raise CoverageError(f"{report.name} is not valid XML.") from error

        if inventory is not None:
            inventory.append({"file": report.relative_to(directory).as_posix(),
                              "sha256": hashlib.sha256(data).hexdigest()})

        packages = root.findall("./packages/package")
        # WHY: A cancelled collection can leave instrumented copies that produce an empty report on the next run;
        # every report must hold lines so a healthy project cannot hide another's missing coverage (NestedSet).
        # WHY: The same direct class lines as the measurement below; coverlet also writes method lines, which do not
        # count.
        # https://github.com/coverlet-coverage/coverlet/blob/master/src/coverlet.core/Reporters/CoberturaReporter.cs
        if root.tag != "coverage" or not packages or not any(package.findall("./classes/class/lines/line")
                                                             for package in packages):
            raise CoverageError(f"{report} is an empty or invalid Cobertura report.")

        if policy["evidenceMaxAgeSeconds"] is not None:
            try:
                timestamp = int(root.get("timestamp", "0"))
            except ValueError:
                timestamp = 0

            if timestamp <= 0 or timestamp - now > FUTURE_TOLERANCE_SECONDS:
                raise CoverageError(f"{report.name} has no valid timestamp.")

            if now - timestamp > policy["evidenceMaxAgeSeconds"]:
                raise CoverageError(f"{report.name} is older than {policy['evidenceMaxAgeSeconds']} seconds.")

        # WHY: coverlet writes file names relative to the common root of the instrumented files, so a report of one
        # assembly and a report of two name the same file differently; only the joined path merges. Several roots
        # (Windows drives) leave a relative name ambiguous.
        # https://github.com/coverlet-coverage/coverlet/blob/master/src/coverlet.core/Reporters/CoberturaReporter.cs
        roots = [element.text or "" for element in root.findall("./sources/source")]
        if len(roots) > 1:
            raise CoverageError(f"{report.name} has several source roots, so its file names are ambiguous.")

        for package in packages:
            lines = merged.setdefault(package.get("name", ""), {})
            for element in package.findall("./classes/class"):
                source = source_key(element.get("filename", ""), roots[0] if roots else "", ordered_prefixes)
                # WHY: Only the class's direct lines count; method details can repeat an uneven subset (MySql).
                for line in element.findall("./lines/line"):
                    # WHY: Cobertura numbers lines from 1 and counts hits from 0, as the measured reports in
                    # tests/data do.
                    key = (source, element.get("name", ""), _integer(line.get("number"), report, "line number",
                                                                    minimum=1))
                    entry = lines.setdefault(key, Line())
                    entry.covered |= _integer(line.get("hits", "0"), report, "hits", minimum=0) > 0
                    condition = line.get("condition-coverage")
                    if condition is not None:
                        match = CONDITION.search(condition)
                        if match is None or not 0 < int(match[2]) or int(match[1]) > int(match[2]):
                            raise CoverageError(f"{report.name} has an invalid condition-coverage value.")

                        # WHY: The same line from several test projects merges conservatively (SafeMigrations).
                        entry.covered_branches = max(entry.covered_branches, int(match[1]))
                        entry.total_branches = max(entry.total_branches, int(match[2]))

    return merged


def counts(lines: list[Line]) -> tuple[dict, dict]:
    """Return the line and branch counters of a set of merged lines."""
    return ({"covered": sum(line.covered for line in lines), "total": len(lines)},
            {"covered": sum(line.covered_branches for line in lines),
             "total": sum(line.total_branches for line in lines)})


def measure(label: str, lines: list[Line], line_floor: float, branch_floor: float | None) -> tuple[str, list[str]]:
    """Return a summary line and the errors of one threshold."""
    measured, branched = counts(lines)
    covered, branches, total = measured["covered"], branched["covered"], branched["total"]
    line_percent = 100 * covered / len(lines) if lines else 0.0
    branch_percent = 100 * branches / total if total else 0.0
    errors = []
    if not lines:
        errors.append(f"{label} has no instrumented lines.")
    elif line_percent < line_floor:
        errors.append(f"{label} line coverage {line_percent:.2f}% is below {line_floor:.2f}%.")

    if branch_floor is None:
        if total:
            errors.append(f"{label} has instrumented branches but declares no branch floor.")
    elif not total:
        errors.append(f"{label} has no instrumented branches.")
    elif branch_percent < branch_floor:
        errors.append(f"{label} branch coverage {branch_percent:.2f}% is below {branch_floor:.2f}%.")

    return (f"{label}: lines {covered}/{len(lines)} ({line_percent:.2f}%), branches {branches}/{total} "
            f"({branch_percent:.2f}%)"), errors


def require_shipped_thresholds(policy: dict, shipped: list[str]) -> None:
    """Require an explicit coverage entry for each package in release.packages."""
    names = {entry["name"] for entry in policy["assemblies"]}
    unmeasured = sorted(set(shipped) - names)
    if unmeasured:
        raise CoverageError(f"Shipped assemblies without a coverage threshold: {', '.join(unmeasured)}.")


def evaluate(merged: dict[str, dict[tuple[str, str, int], Line]], policy: dict, shipped: list[str], *,
             generated: bool = True) -> dict:
    """Check all thresholds and return the summary lines and one finding per assembly and critical class.

    Without generated, a critical class counts only the lines reported under its own name, as the gate did before
    it included the classes compiled from the class's async methods and iterators.
    """
    require_shipped_thresholds(policy, shipped)

    summary, findings = [], []

    def finding(code: str, entry: dict, class_name: str | None, lines: list[Line], problems: list[str]) -> None:
        measured, branched = counts(lines)
        findings.append({"code": code, "assembly": entry.get("assembly", entry["name"]), "class": class_name,
                         "status": "failed" if problems else "passed", "lines": measured, "branches": branched,
                         "minimumLinePercent": entry["minimumLinePercent"],
                         "minimumBranchPercent": entry["minimumBranchPercent"], "problems": problems})

    for entry in policy["assemblies"]:
        lines = list(merged.get(entry["name"], {}).values())
        problems = []
        if lines and not any(line.covered for line in lines):
            problems.append(f"{entry['name']} has no executed lines.")

        text, failures = measure(entry["name"], lines, entry["minimumLinePercent"], entry["minimumBranchPercent"])
        summary.append(text)
        finding("COVERAGE_ASSEMBLY_THRESHOLD", entry, None, lines, problems + failures)

    for entry in policy["criticalClasses"]:
        lines = class_lines(merged, entry, generated=generated)
        if not lines:
            finding("COVERAGE_CLASS_THRESHOLD", entry, entry["name"], lines,
                    [f"The reports have no class {entry['name']}."])
            continue

        text, failures = measure(f"critical class {entry['name']}", lines, entry["minimumLinePercent"],
                                 entry["minimumBranchPercent"])
        summary.append(text)
        finding("COVERAGE_CLASS_THRESHOLD", entry, entry["name"], lines, failures)

    return {"summary": summary, "findings": findings,
            "status": "failed" if any(item["problems"] for item in findings) else "passed"}


def verify(directory: Path, policy: dict, shipped: list[str], *, now: float | None = None,
           checkout_roots: tuple[str, ...] = ()) -> list[str]:
    """Check all thresholds; every shipped assembly must have a threshold and executed lines (NestedSet)."""
    merged = read_reports(directory, policy, time.time() if now is None else now, checkout_roots=checkout_roots)
    result = evaluate(merged, policy, shipped)
    errors = [problem for item in result["findings"] for problem in item["problems"]]
    if errors:
        raise CoverageError(" ".join(errors))

    return result["summary"]


def shipped_assemblies(path: Path | None) -> list[str]:
    """Return release.packages of the release policy, or no names without one."""
    # WHY: The shipped assemblies are the release packages, so there is no second list to keep in sync.
    if path is None or not path.is_file():
        return []

    try:
        packages = json.loads(path.read_text(encoding="utf-8"))["release"]["packages"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise CoverageError(f"Cannot read release.packages of {path.name}.") from error

    if not isinstance(packages, list) or not all(isinstance(name, str) for name in packages):
        raise CoverageError(f"release.packages of {path.name} must be an array of names.")

    return packages


def main(argv: list[str] | None = None) -> int:
    """Run the gate from the command line."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--reports", type=Path, required=True)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--release-policy", type=Path,
                        help="Release policy whose release.packages name the shipped assemblies.")
    parser.add_argument("--checkout-root", action="append", default=[],
                        help="Absolute checkout path used to produce reports; repeat for other runners.")
    parser.add_argument("--base-repository", help="owner/name whose base branch holds the thresholds of a pull "
                                                  "request; needs --base-ref.")
    parser.add_argument("--base-ref", help="Base branch of the pull request, refs/heads/<name>.")
    parser.add_argument("--evidence-out", type=Path,
                        help="Write the coverage evidence of this measurement; needs --repository-root.")
    parser.add_argument("--repository-root", type=Path, help="Checkout whose commit the reports measured.")
    parser.add_argument("--context", choices=("pull-request", "branch", "release-candidate"), default="branch",
                        help="Kind of run that produced the reports.")
    parser.add_argument("--release-version", help="Candidate version in a release-candidate run.")
    parser.add_argument("--patch-base", help="Base commit of the pull request; measures the lines it adds and "
                                             "needs --repository-root.")
    args = parser.parse_args(argv)
    if (args.base_repository is None) != (args.base_ref is None):
        parser.error("--base-repository and --base-ref belong together.")

    if (args.evidence_out is not None or args.patch_base is not None) and args.repository_root is None:
        parser.error("--evidence-out and --patch-base need --repository-root.")

    try:
        policy = load_policy(args.policy)
        shipped = shipped_assemblies(args.release_policy)
        base = None

        if args.base_repository is not None:
            from tools.release_lines.github import GitHub

            # WHY: retain() can restore a measured entry only for this PR. A still-shipped package
            # needs its own entry after merge too. See test_retained_entry_cannot_supply_a_missing_shipped_threshold.
            require_shipped_thresholds(policy, shipped)
            base = read_base_policy(GitHub(), args.base_repository, args.base_ref)
            policy = protect(policy, base)

        inventory: list[dict] = []
        now = time.time()
        merged = read_reports(args.reports, policy, now, checkout_roots=tuple(args.checkout_root),
                              inventory=inventory)
        policy = retain(policy, base, merged)
        result = evaluate(merged, policy, shipped)
        for line in result["summary"]:
            print(line)

        changed = None
        if args.patch_base is not None:
            from tools.coverage import evidence, patch

            changed = patch.measure(merged, policy, patch.added_lines(args.repository_root, args.patch_base),
                                    evidence.tracked_files(args.repository_root), args.patch_base)
            print(patch.summary(changed))

        if args.evidence_out is not None:
            from tools.coverage import evidence

            evidence.write(args.evidence_out, evidence.build(
                merged, policy, shipped, result, inventory, root=args.repository_root, context=args.context,
                release_version=args.release_version, measured_at=now, policy_bytes=args.policy.read_bytes(),
                patch=changed))

        errors = [problem for item in result["findings"] for problem in item["problems"]]
        errors += changed["problems"] if changed else []
        if errors:
            raise CoverageError(" ".join(errors))
    except CoverageError as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
