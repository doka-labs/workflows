"""Qualification of a pull request and of a release candidate.

A pull request attests its tested merge tree once its gate jobs succeeded. A
release candidate is qualified when its commit's tree carries such a pull
request attestation, the candidate's own gate jobs succeeded in the release
run, and its test results are complete.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from xml.etree import ElementTree

from tools.change_scope import scope as change_scope
from tools.coverage import coverage
from tools.coverage import evidence as coverage_evidence
from tools.dependency_audit.audit import source_projects
from tools.quality_dashboard import config as dashboard
from tools.quality_dashboard import quality, reports
from tools.release_lines import attestation, report_delivery
from tools.release_lines import policy as policies
from tools.release_lines.github import GitHubError

# WHY: Preserve the existing bound on signed tree lookups, including the final full tree.
# docs/workflows/pull-requests.md
MAX_QUALIFICATION_TREES = 50
TRX_FAILURES = ("failed", "error", "timeout", "aborted", "passedButRunAborted", "notRunnable", "disconnected")
TRX_FAILED_OUTCOMES = ("Failed", "Error", "Timeout", "Aborted")
TRX_NAMESPACE = "{http://microsoft.com/schemas/VisualStudio/TeamTest/2010}"
# WHY: The VSTest adapter and the testing platform write a skip reason to different elements of the same TRX
# schema, and the schema has no public specification. Measured on SDK 10.0.404 (files in tests/data):
# xunit.runner.visualstudio 4.0.1 under VSTest ("dotnet test --logger trx") names the adapter
# executor://xunit/VsTestRunner3/<platform>/ for xUnit v3 4.0.3 and xUnit v2 2.9.3 alike and writes
# Output/ErrorInfo/Message; the xUnit report under the Microsoft Testing Platform ("dotnet test --report-xunit-trx")
# names executor://<run id>/xunit.v3/<version> and writes Output/StdOut. MySql runs both, VSTest on maintenance/10.x
# and the testing platform on main; SafeMigrations runs xUnit v2 under VSTest. A runner whose layout was not
# measured is refused instead of read from a guessed element.
# https://github.com/xunit/visualstudio.xunit
# https://xunit.net/docs/getting-started/v3/microsoft-testing-platform
TRX_SKIP_REASONS = (
    (re.compile(r"executor://xunit/VsTestRunner3/"), ("Output", "ErrorInfo", "Message")),
    (re.compile(r"executor://[0-9a-f-]{36}/xunit\.v3/"), ("Output", "StdOut")),
)
WORKFLOW_REF = re.compile(r"([^/]+/[^/]+)/(\.github/workflows/[^@]+)@(.+)\Z")
# WHY: An MSBuild configuration name as dotnet pack --configuration takes it; anything else could inject properties.
CONFIGURATION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\Z")


class QualificationError(RuntimeError):
    """A gate, a test result or an attestation does not qualify the candidate."""


def git_tree(root: Path, commit: str) -> str:
    """Return the tree ID of a commit in a checkout."""
    completed = subprocess.run(["git", "-C", str(root), "rev-parse", f"{commit}^{{tree}}"], capture_output=True,
                               text=True, timeout=60, check=False)
    tree = completed.stdout.strip()
    if completed.returncode or not attestation.TREE.fullmatch(tree):
        raise QualificationError(f"Cannot read the tree of {commit}.")

    return tree


def workflow_path(environment: dict) -> str:
    """Return the workflow file path of the running (calling) workflow."""
    match = WORKFLOW_REF.fullmatch(environment.get("GITHUB_WORKFLOW_REF", ""))
    if match is None or match[1] != environment.get("GITHUB_REPOSITORY"):
        raise QualificationError("GITHUB_WORKFLOW_REF does not name a workflow of this repository.")

    return match[2]


def run_jobs(api, repository: str, run_id: str, *, attempt: str | None = None) -> list[dict]:
    """List jobs of a specific producer attempt or the latest gate jobs."""
    route = f"attempts/{attempt}/jobs?" if attempt else "jobs?filter=latest&"
    jobs = []
    for page in range(1, 102):
        response = api.request(f"repos/{repository}/actions/runs/{run_id}/{route}per_page=100&page={page}")
        entries = response.get("jobs") if isinstance(response, dict) else None
        if not isinstance(entries, list):
            raise QualificationError("The job listing of this run is invalid.")

        jobs.extend(entries)
        if len(entries) < 100:
            return jobs

    raise QualificationError("The job listing of this run exceeded its page bound.")


def require_gate_jobs(jobs: list[dict], names: list[str]) -> list[dict]:
    """Require every gate job, including all of its matrix rows, to have succeeded in this run."""
    # WHY: GitHub names a job of a called workflow "<caller job> / <job>" and a matrix row "<job> (<values>)", as the
    # job listings show (NestedSet run 44952104737 "Qualification / SQLite integration tests", MySql
    # "qualification / spec-test-suite (mysql84)"); the documentation does not describe the format. Skipped is not
    # success (MySql's selection rule).
    result = []
    for name in names:
        matches = [job for job in jobs if job.get("name") == name or str(job.get("name", "")).startswith(f"{name} (")]
        if not matches or any(job.get("status") != "completed" or job.get("conclusion") != "success"
                              for job in matches):
            raise QualificationError(f"Gate job '{name}' is missing, skipped or unsuccessful in this run.")

        result.append({"name": name, "jobs": sorted(job["name"] for job in matches), "conclusion": "success"})

    return result


def pr_predicate(api, policy: dict, environment: dict, event: dict, root: Path) -> tuple[str, dict]:
    """Return the tested merge tree and the predicate of a pull request qualification."""
    if environment.get("GITHUB_EVENT_NAME") != "pull_request":
        raise QualificationError("A pull request qualification is created only for pull_request runs.")

    pull = event.get("pull_request", {})
    merge = environment.get("GITHUB_SHA", "")
    # WHY: For pull_request, GITHUB_SHA is "the SHA of the merge commit on the merge branch"; its tree is what
    # the run tested.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request
    if git_tree(root, "HEAD") != git_tree(root, merge):
        raise QualificationError("The checkout is not the merge commit this run tested.")

    base = f"refs/heads/{pull.get('base', {}).get('ref', '')}"
    policies.check_pr_base(policy, base)
    path = workflow_path(environment)
    names = [gate["name"] for gate in policy["qualification"]["gates"]
             if gate["kind"] == "protected-check" and gate["workflow"] == path]
    if not names:
        raise QualificationError(f"The release policy declares no protected-check gate for {path}.")

    gates = require_gate_jobs(run_jobs(api, policy["repository"], environment["GITHUB_RUN_ID"]), names)
    tree = git_tree(root, merge)
    base_sha = pull.get("base", {}).get("sha", "")

    # WHY: Recompute both partial scopes from the tested merge commit. The release checks the same tree pair.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request
    try:
        scope = change_scope.classify(root, base_sha, merge)["scope"]
    except change_scope.ScopeError as error:
        raise QualificationError(f"Cannot classify the pull request change: {error}") from error

    # WHY: Keep the published docs/full contract and existing consumers on v1. Only reduced needs a new type.
    # docs/predicates/pr-qualification-v1.md, docs/predicates/pr-qualification-v2.md
    version = 2 if scope == "reduced" else 1
    return tree, {"schemaVersion": version, "repository": policy["repository"], "pullRequest": pull.get("number"),
                  "baseRef": base, "baseSha": base_sha, "baseTree": git_tree(root, base_sha),
                  "headSha": pull.get("head", {}).get("sha"), "mergeCommit": merge, "tree": tree,
                  "workflow": path, "scope": scope, "gates": gates}


def restore_projects(root: Path) -> None:
    """Restore the locked dependency graph of the projects used for qualification."""
    # WHY: Restore must use the same inventory as MSBuild property evaluation. A separate shell scan restored
    # projects in nested hidden directories even though the evaluation excludes them. Locked mode prevents changes
    # to the lockfile. NuGetAudit stays disabled here because dependency audit and review are separate checks.
    # https://learn.microsoft.com/en-us/dotnet/core/tools/dotnet-restore
    # https://learn.microsoft.com/en-us/nuget/concepts/auditing-packages
    for project in source_projects(root):
        command = ["dotnet", "restore", str(project), "--locked-mode", "-p:NuGetAudit=false"]
        try:
            completed = subprocess.run(command, cwd=root, check=False)
        except OSError as error:
            raise QualificationError(f"Cannot start restore of {project.relative_to(root)}.") from error

        if completed.returncode:
            raise QualificationError(f"Cannot restore {project.relative_to(root)} in locked mode.")


def test_projects(root: Path) -> dict[str, str]:
    """Return the test projects of a restored checkout as assembly name to relative project path."""
    # WHY: Whether a project is a test project is decided by MSBuild evaluation (IsTestProject=true, set for example
    # by Microsoft.NET.Test.Sdk.props), not by the project XML: MySql has helper and smoke projects without the
    # property, and NestedSet's shared Specification.Tests library evaluates to false.
    result = {}
    for project in source_projects(root):
        properties = evaluate(root, project, ["IsTestProject", "AssemblyName"])
        if properties.get("IsTestProject", "").lower() == "true":
            name = properties.get("AssemblyName") or project.stem
            if name in result:
                raise QualificationError(f"Two test projects build the assembly {name}.")

            result[name] = project.relative_to(root).as_posix()

    return result


def evaluate(root: Path, project: Path, names: list[str], settings: dict[str, str] | None = None) -> dict[str, str]:
    """Return MSBuild-evaluated properties of a restored project, optionally with global properties set."""
    from tools.release_lines.package_validation import property_arguments

    command = ["dotnet", "msbuild", str(project), "-nologo", *(f"-getProperty:{name}" for name in names),
               *property_arguments(settings or {})]
    # WHY: The CLI "looks for a global.json file iteratively navigating the path upward from the current working
    # directory"; the job runs in the checkout of this repository, whose global.json pins another SDK.
    # https://learn.microsoft.com/dotnet/core/tools/global-json
    completed = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=300, check=False)
    try:
        properties = json.loads(completed.stdout)["Properties"]
    except (ValueError, KeyError, TypeError) as error:
        raise QualificationError(f"MSBuild cannot evaluate {project.relative_to(root)}.") from error

    if completed.returncode:
        raise QualificationError(f"MSBuild cannot evaluate {project.relative_to(root)}.")

    return properties


def require_package_validation(root: Path, package_ids: list[str], *, package_dir: Path, version: str,
                               configuration: str, work: Path, run=subprocess.run, fetcher=None,
                               verifier=None) -> list[dict]:
    """Require each release package to come from a project that validates it, and validate its exact archive."""
    # WHY: "EnablePackageValidation runs a series of checks after the Pack task"; MySql, SafeMigrations and
    # NestedSet enable it for every shipped project, and only NestedSet sets a baseline version. The property is
    # read in the pack's configuration and version, because a project can set it for one configuration only.
    # https://learn.microsoft.com/dotnet/fundamentals/apicompat/package-validation/overview
    # WHY: Microsoft offers the same validation "as an MSBuild task or using the Microsoft.DotNet.ApiCompat.Tool
    # global tool"; the tool checks the archive the candidate ships, independent of how the pack job ran.
    # https://learn.microsoft.com/dotnet/fundamentals/apicompat/global-tool
    from tools.release_lines import package_validation as validation
    from tools.release_publication import nuget, packages

    fetcher = fetcher or nuget.fetch
    verifier = verifier or nuget.verify_signature
    if not CONFIGURATION.fullmatch(configuration):
        raise QualificationError("The pack configuration must be an MSBuild configuration name.")

    policies.parse_version(version)
    settings = {"Configuration": configuration, "Version": version, "PackageVersion": version}
    expected = {f"{name}.{version}.nupkg" for name in package_ids}
    if {path.name for path in package_dir.glob("*.nupkg")} != expected:
        raise QualificationError("The package artifact does not hold exactly the release packages of this version.")

    found = {}
    for project in source_projects(root):
        properties = evaluate(root, project, ["PackageId", "IsPackable", "EnablePackageValidation"], settings)
        if properties.get("IsPackable", "").lower() != "true" or properties.get("PackageId") not in package_ids:
            continue

        if properties["PackageId"] in found:
            raise QualificationError(f"Two projects pack {properties['PackageId']}.")

        if properties.get("EnablePackageValidation", "").lower() != "true":
            raise QualificationError(f"{project.relative_to(root)} packs {properties['PackageId']} without "
                                     f"EnablePackageValidation in {configuration}.")

        found[properties["PackageId"]] = project

    missing = sorted(set(package_ids) - set(found))
    if missing:
        raise QualificationError(f"No packable project produces {', '.join(missing)}.")

    try:
        tool = validation.install_tool(root, work / "tool", run=run, fetcher=fetcher, verifier=verifier)
        result = []
        for name, project in sorted(found.items()):
            # WHY: The build evaluates the project with the pack's configuration and version, so its assets file must
            # come from a restore with the same properties: a target framework that depends on them otherwise fails
            # with NETSDK1005 ("Assets file doesn't have a target"). Locked mode keeps the lockfile unchanged.
            # https://learn.microsoft.com/dotnet/core/tools/sdk-errors/netsdk1005
            restored = run(["dotnet", "restore", str(project), "--locked-mode", "-p:NuGetAudit=false",
                            *validation.property_arguments(settings)], cwd=root, check=False)
            if restored.returncode:
                raise QualificationError(f"Cannot restore {project.relative_to(root)} in {configuration} in locked "
                                         "mode.")

            # WHY: The SDK validates with the references of each inner build, which exist only after a build; the
            # pack builds the same way before it validates. --no-restore keeps the graph restored right above.
            # https://learn.microsoft.com/dotnet/core/tools/dotnet-build
            completed = run(["dotnet", "build", str(project), "--no-restore",
                             *validation.property_arguments(settings)], cwd=root, check=False)
            if completed.returncode:
                raise QualificationError(f"Cannot build {project.relative_to(root)} in {configuration}.")

            package = package_dir / f"{name}.{version}.nupkg"
            if package.is_symlink() or not package.is_file():
                raise QualificationError(f"The release package {package.name} must be a regular file.")

            digest = packages.sha256(package)
            state = validation.collect(root, project, settings, run=run)
            references = validation.references(root, project, settings, state, run=run)
            baseline = validation.baseline(state, work / "baseline" / name, root, fetcher=fetcher, verifier=verifier)
            # WHY: The tool targets net8.0 with rollForward Major and so starts on the lowest major runtime from 8 on,
            # while the SDK's Roslyn that the pack used, which CollectApiCompatInputs names, needs the SDK's own
            # runtime. DOTNET_ROLL_FORWARD overrides runtimeconfig.json; LatestMajor picks the highest installed one.
            # https://learn.microsoft.com/dotnet/core/versions/selection
            completed = run([str(tool), *validation.tool_arguments(state, package, references, baseline)],
                            cwd=root, check=False, env={**os.environ, "DOTNET_ROLL_FORWARD": "LatestMajor"})
            if completed.returncode or packages.sha256(package) != digest:
                raise QualificationError(f"Package validation of {package.name} failed.")

            result.append({"package": name, "project": project.relative_to(root).as_posix(),
                           "configuration": configuration, "nupkg": package.name, "sha256": digest,
                           "baselineVersion": state["properties"].get("PackageValidationBaselineVersion") or None})
    except validation.PackageValidationError as error:
        raise QualificationError(str(error)) from error

    return result


def read_trx(path: Path) -> list[dict]:
    """Return the results of a TRX file with test ID, outcome, assembly and skip reason."""
    try:
        root = ElementTree.parse(path).getroot()
    except (ElementTree.ParseError, OSError) as error:
        raise QualificationError(f"{path.name} is not a readable TRX file.") from error

    assemblies, layouts = {}, {}
    for test in root.iter(f"{TRX_NAMESPACE}UnitTest"):
        method = test.find(f"{TRX_NAMESPACE}TestMethod")
        code_base = method.get("codeBase") if method is not None else None
        if not test.get("id") or not code_base:
            raise QualificationError(f"{path.name} has a test definition without its assembly.")

        adapter = method.get("adapterTypeName", "")
        layout = next((path for pattern, path in TRX_SKIP_REASONS if pattern.match(adapter)), None)
        if layout is None:
            raise QualificationError(f"{path.name} comes from the test adapter {adapter or '(none)'}, whose TRX "
                                     "layout is not known; only the xUnit v3 VSTest adapter and the xUnit report "
                                     "of the Microsoft Testing Platform are read.")

        assemblies[test.get("id")] = Path(code_base.replace("\\", "/")).stem
        layouts[test.get("id")] = layout

    # WHY: The summary must agree with the results: NestedSet requires Counters with total equal to the number of
    # results and failed 0, MySql failed 0. A run that errored, timed out or was aborted can still contain only
    # passing results, so every failure counter of the TRX summary must be 0 too.
    summary = root.find(f"{TRX_NAMESPACE}ResultSummary")
    counters = summary.find(f"{TRX_NAMESPACE}Counters") if summary is not None else None
    if counters is None:
        raise QualificationError(f"{path.name} has no result summary.")

    if summary.get("outcome") in TRX_FAILED_OUTCOMES or any(counters.get(name, "0") != "0" for name in TRX_FAILURES):
        raise QualificationError(f"{path.name} reports a failed, errored, timed out or aborted run.")

    results = []
    for result in root.iter(f"{TRX_NAMESPACE}UnitTestResult"):
        identity = result.get("testId")
        if identity not in assemblies:
            raise QualificationError(f"{path.name} has a result without a test definition.")

        message = result.find("/".join(f"{TRX_NAMESPACE}{name}" for name in layouts[identity]))
        results.append({"testId": identity, "outcome": result.get("outcome"), "assembly": assemblies[identity],
                        "reason": (message.text or "").strip() if message is not None else ""})

    if counters.get("total") != str(len(results)):
        raise QualificationError(f"{path.name} summarizes another number of results than it contains.")

    return results


def check_tests(trx_files: list[Path], projects: dict[str, str], skip_projects: set[str], *,
                root: Path | None = None) -> list[dict]:
    """Require complete and passing results for every test project, and no result file twice."""
    if not trx_files:
        raise QualificationError("No TRX test results were provided.")

    summary = {name: {"project": path, "passed": 0, "skipped": 0, "trx": []} for name, path in projects.items()}
    seen = {}
    for path in sorted(trx_files):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        # WHY: A result counted twice is recognized by the file, not by a test ID. Measured on real files: under
        # VSTest the ID of a test follows from its name, so the same test has the same ID in the run of every
        # database engine, and a theory whose rows are not enumerated at discovery has one ID for all its results;
        # under the Microsoft Testing Platform the xUnit report assigns new IDs in every run. An ID therefore
        # tells nothing about two runs, and one run cannot produce two files with the same bytes, because every
        # result carries its own execution ID and times.
        if digest in seen:
            raise QualificationError(f"{seen[digest]} and {path.parent.name}/{path.name} are the same result file.")

        seen[digest] = f"{path.parent.name}/{path.name}"
        touched = {}
        for result in read_trx(path):
            assembly = result["assembly"]
            if assembly not in summary:
                raise QualificationError(f"{path.name} contains results of {assembly}, which is not a test project.")

            counts = touched.setdefault(assembly, {"passed": 0, "skipped": 0})
            outcome = result["outcome"]
            if outcome == "Passed":
                summary[assembly]["passed"] += 1
                counts["passed"] += 1
            elif outcome == "NotExecuted":
                # WHY: Skips are accepted only in projects the policy names, and only with a reason; whether the
                # reason is right is checked by the repository's own tests (for MySql its specification ledger).
                if summary[assembly]["project"] not in skip_projects and assembly not in skip_projects:
                    raise QualificationError(f"{assembly} skipped test {result['testId']}; the policy accepts no "
                                             "skips there.")

                if not result["reason"]:
                    raise QualificationError(f"{assembly} skipped test {result['testId']} without a reason.")

                summary[assembly]["skipped"] += 1
                counts["skipped"] += 1
            else:
                raise QualificationError(f"Test {result['testId']} of {assembly} ended with {outcome}.")

        # WHY: The totals of a project add up all its runs, for example one per database engine. Each file
        # therefore records its own counts and its run; the file names alone repeat from run to run. The run is
        # the first directory below the result directory, where the results of each artifact are extracted under
        # the name of the artifact (artifacts.download); a file directly in the result directory belongs to the
        # one run that directory holds.
        below = path.relative_to(root).parts if root is not None else ()
        run = below[0] if len(below) > 1 else path.parent.name
        for assembly, counts in touched.items():
            summary[assembly]["trx"].append({"file": path.name, "sha256": digest, "run": run, **counts})

    empty = sorted(name for name, item in summary.items() if item["passed"] + item["skipped"] == 0)
    if empty:
        raise QualificationError(f"Test projects without results: {', '.join(empty)}.")

    return [{"assembly": name, **item} for name, item in sorted(summary.items())]


def first_parent_history(root: Path, commit: str) -> dict[str, tuple[int, str]]:
    """Index the candidate and its first parents by commit, with distance and tree."""
    if not attestation.TREE.fullmatch(commit):
        raise QualificationError(f"Invalid candidate commit {commit}.")

    # WHY: Git stops at a shallow boundary. Any visible strict first parent is closer than all
    # hidden ancestors, so even a shallow checkout can prove a complete chain to a full run.
    # https://git-scm.com/docs/shallow
    # A merge's other parents belong to the topic branch. A rebase can put several commits
    # between the signed base and the tested tree. Read both hashes once for all protected workflows.
    # https://git-scm.com/docs/git-rev-list#Documentation/git-rev-list.txt---first-parent
    # https://git-scm.com/docs/pretty-formats
    # https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/about-merge-methods-on-github
    command = ["git", "--no-replace-objects", "-C", str(root), "rev-list", "--first-parent"]
    result = subprocess.run([*command, "--no-commit-header", "--format=%H %T", commit],
                            capture_output=True, text=True, timeout=60, check=False)
    if result.returncode or not result.stdout.startswith(commit + " "):
        raise QualificationError(f"Cannot read the first-parent history of {commit}.")

    history = {}
    for distance, line in enumerate(result.stdout.splitlines()):
        sha, tree = line.split()
        history[sha] = (distance, tree)

    # WHY: A local replacement can make the checkout present a different tree for the same SHA.
    # The release subject must agree with the original commit. https://git-scm.com/docs/git-replace
    if history[commit][1] != git_tree(root, commit):
        raise QualificationError(f"The checkout tree differs from the original commit {commit}.")

    return history


def verify_pr_qualification(subject: Path, repository: str, commit: str, source_ref: str, workflow: str, *,
                            history: dict[str, tuple[int, str]], names: list[str], api, verify=attestation.verify) -> dict:
    """Select the closest signed base on the release line across both predicate types."""
    distance, tree = history[commit]

    # WHY: gh verifies one predicate type at a time. Never interpret a verification error as an absent type.
    # https://cli.github.com/manual/gh_attestation_verify
    # https://docs.github.com/en/rest/repos/attestations#list-attestations
    matching = []
    outside_line = False
    for kind in (attestation.PR_QUALIFICATION, attestation.PR_REDUCED):
        if not attestation.exists(api, repository, subject, kind):
            continue

        for item in verify(subject, repository, kind):
            predicate = item["predicate"]
            if (predicate.get("tree") != tree or predicate.get("repository") != repository
                    or predicate.get("baseRef") != source_ref or predicate.get("workflow") != workflow):
                continue

            # WHY: An unmerged revert can attest a previous tree again. Its base is at or ahead of
            # that previous commit. Only strict first parents move the walk toward the root.
            # docs/predicates/pr-qualification-v1.md
            base = predicate.get("baseSha")
            if not isinstance(base, str) or not attestation.TREE.fullmatch(base):
                raise QualificationError(f"The qualification of {tree} has no valid baseSha.")

            if base not in history:
                outside_line = True
                continue

            if history[base][0] <= distance:
                continue

            # WHY: v1 never certified a reduced change. The signer is the same for both contracts.
            # docs/predicates/pr-qualification-v1.md, docs/predicates/pr-qualification-v2.md
            version = 2 if kind == attestation.PR_REDUCED else 1
            if (type(predicate.get("schemaVersion")) is not int or predicate["schemaVersion"] != version
                    or (predicate.get("scope") == "reduced") != (version == 2)):
                raise QualificationError(f"The qualification of {tree} does not match {kind}.")

            matching.append(item)

    if not matching:
        if outside_line:
            raise QualificationError(f"No signed base for {tree} on the first-parent line of {commit}. "
                                     "If the checkout is shallow, fetch the missing history.")

        raise QualificationError(f"No pull request into {source_ref} qualified tree {tree} with {workflow}.")

    # WHY: Validate the nearest base before considering any gates. A broken step must never
    # fall back to a more distant full qualification. A signed tree alone does not identify a commit.
    # docs/predicates/pr-qualification-v1.md
    closest = min((item["predicate"]["baseSha"] for item in matching), key=lambda sha: history[sha][0])
    candidates = [item for item in matching if item["predicate"]["baseSha"] == closest]

    # WHY: Only attempts of the same run have a documented order. Independent runs on the same
    # base must agree on scope and each must prove all required gates. Their IDs carry no chronology.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#github-context
    attempts = {}
    for item in candidates:
        run = item["runId"]
        attempts[run] = max(attempts.get(run, 0), item["attempt"])

    proofs = [item for item in candidates if item["attempt"] == attempts[item["runId"]]]
    for item in proofs:
        predicate = item["predicate"]
        if predicate.get("baseTree") != history[closest][1]:
            raise QualificationError(f"The signed baseTree of {tree} does not match commit {closest}.")

        if predicate.get("scope") != proofs[0]["predicate"].get("scope"):
            raise QualificationError(f"Conflicting scopes for {tree} on base {closest}.")

        attested = {gate["name"] for gate in predicate.get("gates", []) if gate.get("conclusion") == "success"}
        missing = sorted(set(names) - attested)
        if missing:
            raise QualificationError(f"The pull request qualification of {workflow} at {tree} lacks gates: "
                                     f"{', '.join(missing)}.")

    # WHY: The release predicate records one witness. Choose a stable representative only after
    # all equivalent proofs have passed, independent of the order returned by GitHub.
    # docs/predicates/release-qualification-v1.md
    return min(proofs, key=lambda item: item["runId"])


def qualification_chain(root: Path, repository: str, commit: str, source_ref: str, workflow: str, names: list[str], *,
                        history: dict[str, tuple[int, str]], api, verify=attestation.verify) -> tuple[dict, list[dict]]:
    """Check each attested step back to a full run of this workflow on the same line."""
    chain = []

    with tempfile.TemporaryDirectory(prefix="pr-chain-") as directory:
        for _ in range(MAX_QUALIFICATION_TREES):
            current = history[commit][1]
            subject = attestation.tree_subject(Path(directory), current)
            pr = verify_pr_qualification(subject, repository, commit, source_ref, workflow, history=history,
                                         names=names, api=api, verify=verify)
            predicate = pr["predicate"]
            scope = predicate.get("scope")
            if scope == "full":
                return pr, chain

            base = predicate["baseTree"]
            if scope not in ("docs", "reduced"):
                raise QualificationError(f"The pull request qualification of {current} has no valid scope or base.")

            # WHY: Changing the policy or MSBuild definitions forces a full run. Each partial step therefore
            # shares the candidate's rules. Dashboard settings can change, so classify reads both Git objects.
            # docs/workflows/pull-requests.md
            try:
                result = change_scope.classify(root, base, current)
            except change_scope.ScopeError as error:
                raise QualificationError(f"Cannot compare {base} with {current}: {error}") from error

            if result["scope"] != scope:
                paths = ", ".join(result["nonDocumentation"])
                raise QualificationError(f"The change from {base} to {current} was attested as {scope} "
                                         f"but classified as {result['scope']}: {paths}.")

            chain.append({"tree": current, "scope": scope})
            commit = predicate["baseSha"]

    raise QualificationError(f"No full qualification within {MAX_QUALIFICATION_TREES} trees.")


def protected_gates(root: Path, repository: str, commit: str, source_ref: str, policy: dict, *,
                    api, verify=attestation.verify) -> list[dict]:
    """Return each protected gate with its full qualification and the steps since that run."""
    gates = []
    protected = {}
    for gate in policy["qualification"]["gates"]:
        if gate["kind"] == "protected-check":
            protected.setdefault(gate["workflow"], []).append(gate["name"])

    if not protected:
        return []

    history = first_parent_history(root, commit)
    for workflow, names in sorted(protected.items()):
        pr, chain = qualification_chain(root, repository, commit, source_ref, workflow, names, history=history,
                                        api=api, verify=verify)

        # WHY: Keep the published meaning and shape of documentationTrees. Only a mixed or reduced chain
        # needs an additional ordered record. Older releases have neither reduced steps nor the extra field.
        # docs/predicates/release-qualification-v1.md
        docs = [step["tree"] for step in chain if step["scope"] == "docs"]
        evidence: dict = {"documentationTrees": docs}
        if len(docs) != len(chain):
            evidence["qualificationSteps"] = chain

        gates.extend({"name": name, "kind": "protected-check", "workflow": workflow, "runId": pr["runId"],
                      "attempt": pr["attempt"], "pullRequest": pr["predicate"].get("pullRequest"),
                      "tree": pr["predicate"]["tree"], **evidence} for name in names)

    return gates


def read_coverage_evidence(path: Path, environment: dict, root: Path, *, tree: str, version: str,
                           packages: list[str]) -> tuple[dict, str]:
    """Return the coverage evidence of this run's gate and its digest, after checking that it is this candidate's."""
    try:
        data = path.read_bytes()
        document = coverage_evidence.parse(data)
        policy_bytes = (root / coverage.POLICY_PATH).read_bytes()
        policy = coverage.parse_policy(policy_bytes)
    except (OSError, coverage.CoverageError) as error:
        raise QualificationError(f"The coverage evidence cannot be used: {error}") from error

    identity = document["identity"]
    # WHY: An artifact name alone proves nothing about its content. The evidence must name this repository, the
    # commit and tree being qualified, this version and this run; an earlier attempt of this run is accepted
    # because a re-run reuses the gate job that succeeded ("Jobs that aren't included keep their outputs from the
    # previous attempt").
    # https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs
    expected = {"repository": environment.get("GITHUB_REPOSITORY"),
                "repositoryId": environment.get("GITHUB_REPOSITORY_ID"), "commit": environment.get("GITHUB_SHA"),
                "tree": tree, "runId": environment.get("GITHUB_RUN_ID"), "context": "release-candidate",
                "releaseVersion": version,
                # WHY: The gate and the qualification are pinned together, so both ran the tools of one commit;
                # evidence of another tool version could follow other rules than this reader checks.
                "workflowRepository": environment.get("EVIDENCE_WORKFLOW_REPOSITORY"),
                "workflowCommit": environment.get("EVIDENCE_WORKFLOW_SHA")}
    differing = sorted(name for name, value in expected.items() if identity[name] != value)
    if differing:
        raise QualificationError(f"The coverage evidence belongs to another candidate or run: {', '.join(differing)}.")

    if identity["runAttempt"] > int(environment.get("GITHUB_RUN_ATTEMPT", "0")):
        raise QualificationError("The coverage evidence comes from a later attempt than this qualification.")

    # WHY: The shared reader also replays historical releases. Both jobs use the same tool commit, so this
    # candidate's gate always writes the rule (tools/coverage/evidence.py, build), even for an empty class
    # list. Accepting its absence here would let a passing evaluation omit generated code.
    # https://github.com/doka-labs/workflows/blob/v0.11.0/.github/workflows/coverage-gate.yml#L106
    # https://github.com/doka-labs/workflows/blob/v0.11.0/.github/workflows/release-qualification.yml#L169
    if not coverage_evidence.counts_generated(document):
        raise QualificationError("The candidate's coverage evidence is missing measurement.criticalClasses.")

    if document["evaluation"]["status"] != "passed":
        raise QualificationError("The coverage evidence reports a failed coverage gate.")

    # WHY: The release run measures a merged commit, so the gate enforced the policy file of that commit as it is;
    # evidence of other thresholds or other shipped assemblies is not this candidate's measurement.
    measured = document["policy"]
    if (measured["sha256"] != hashlib.sha256(policy_bytes).hexdigest() or measured["snapshot"] != policy
            or measured["shippedAssemblies"] != sorted(packages)):
        raise QualificationError("The coverage evidence was measured against another policy than the candidate's.")

    return document, hashlib.sha256(data).hexdigest()


def require_coverage_input(root: Path, coverage_path: Path | None) -> None:
    """Require the coverage evidence when the repository enables the quality dashboard."""
    try:
        enabled = dashboard.load(root)["enabled"]
    except dashboard.ConfigError as error:
        raise QualificationError(str(error)) from error

    # WHY: A repository with a dashboard publishes the evidence of every release, so its candidate does not
    # qualify without it; a repository without one qualifies as before and its predicate has no evidence field.
    if enabled and coverage_path is None:
        raise QualificationError("The repository enables the quality dashboard, so the qualification needs the "
                                 "coverage evidence of this run's coverage gate.")


def check_regression(api, repository: str, document: dict, policy: dict, *, version: str, line: str,
                     verify=attestation.verify, download=None) -> dict:
    """Compare the candidate's coverage with the previous release of its line and enforce the regression block."""
    from tools.quality_dashboard import catalog, comparison

    options = {} if download is None else {"download": download}
    try:
        earlier = catalog.find_baseline(api, repository, version, line, verify=verify, **options)
    except (catalog.CatalogError, GitHubError) as error:
        # WHY: An earlier release that names evidence must have it; a failed read is not a missing baseline, so
        # it stops the qualification instead of letting a regression pass unmeasured.
        raise QualificationError(f"Cannot read the baseline of the regression check: {error}") from error

    result = comparison.compare(earlier["evidence"]["coverage"] if earlier else None, document,
                                policy["regression"])
    if result["problems"]:
        raise QualificationError(f"Coverage regressed against {earlier['tag']}: {' '.join(result['problems'])}")

    return {"baseline": earlier["tag"] if earlier else None, **result}


def write_evidence(output: Path, coverage_path: Path, document: dict, digest: str, environment: dict, *,
                   snapshot: dict, gates: list[dict], tests: list[dict], regression: dict,
                   now: float) -> dict[str, str]:
    """Write both evidence files next to the predicates and return their digests by asset name."""
    directory = output / "evidence"
    directory.mkdir(parents=True, exist_ok=True)
    # WHY: The bytes the gate uploaded are kept as they are; a file serialized again could differ from the bytes
    # whose digest the gate's evidence artifact holds.
    (directory / quality.COVERAGE_ASSET).write_bytes(coverage_path.read_bytes())
    qualified = datetime.datetime.fromtimestamp(int(now), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        report = quality.build(document, digest, release_line=snapshot["sourceRef"],
                               qualification_only=snapshot["qualificationOnly"],
                               run_attempt=int(environment["GITHUB_RUN_ATTEMPT"]), tests=tests, gates=gates,
                               qualified_at=qualified, regression=regression)
        written = coverage_evidence.write(directory / quality.QUALITY_ASSET, report)
    except coverage.CoverageError as error:
        raise QualificationError(f"The quality evidence cannot be written: {error}") from error

    return {quality.COVERAGE_ASSET: digest, quality.QUALITY_ASSET: written}


def qualify(api, environment: dict, root: Path, *, version: str, qualification_only: bool, trx_dir: Path,
            output: Path, package_dir: Path, pack_configuration: str = "Release", coverage_path: Path | None = None,
            verify=attestation.verify, run=subprocess.run, fetcher=None, verifier=None, now=None) -> dict:
    """Qualify the checked-out candidate and write the subject and both predicates; return a summary."""
    repository = environment.get("GITHUB_REPOSITORY", "")
    source_ref = environment.get("GITHUB_REF", "")
    commit = environment.get("GITHUB_SHA", "")
    if git_tree(root, "HEAD") != git_tree(root, commit):
        raise QualificationError("The checkout is not the commit of this run.")

    from tools.release_lines.coordinator import observe_authority

    authority = observe_authority(api, repository)
    policy = authority["policy"]
    snapshot = policies.freeze_line(policy, source_ref, version, policy_commit=authority["commit"],
                                    qualification_only=qualification_only)
    tree = git_tree(root, commit)
    subject = attestation.tree_subject(output, tree)
    gates = protected_gates(root, repository, commit, source_ref, policy, api=api, verify=verify)
    produced = [gate["name"] for gate in policy["qualification"]["gates"] if gate["kind"] == "candidate-produced"]
    foreign = sorted(gate["name"] for gate in policy["qualification"]["gates"]
                     if gate["kind"] == "candidate-produced" and gate["workflow"] != workflow_path(environment))
    if foreign:
        raise QualificationError(f"The gates {', '.join(foreign)} belong to another workflow than this release run.")

    if produced:
        for gate in require_gate_jobs(run_jobs(api, repository, environment["GITHUB_RUN_ID"]), produced):
            gates.append({**gate, "kind": "candidate-produced", "runId": int(environment["GITHUB_RUN_ID"]),
                          "attempt": int(environment["GITHUB_RUN_ATTEMPT"])})

    skips = {item["project"] for item in policy["qualification"]["testResults"]["skips"]}
    tests = check_tests(sorted(trx_dir.rglob("*.trx")), test_projects(root), skips, root=trx_dir)
    with tempfile.TemporaryDirectory(prefix="package-validation-") as work:
        validated = require_package_validation(root, policy["release"]["packages"], package_dir=package_dir,
                                               version=version, configuration=pack_configuration, work=Path(work),
                                               run=run, fetcher=fetcher, verifier=verifier)
    predicate = {"schemaVersion": 1, "repository": repository, "sourceRef": source_ref, "commit": commit,
                 "tree": tree, "version": version, "snapshot": snapshot, "gates": gates, "tests": tests,
                 "packageValidation": validated}
    require_coverage_input(root, coverage_path)
    if coverage_path is not None:
        document, digest = read_coverage_evidence(coverage_path, environment, root, tree=tree, version=version,
                                                  packages=policy["release"]["packages"])
        # WHY: The predicate names both files by digest, so the attestation of this qualification binds their
        # bytes: the candidate and the publication accept only files with these digests. The quality evidence is
        # written before the predicate and holds no digest of it, so no file names a digest that depends on itself.
        regression = check_regression(api, repository, document, document["policy"]["snapshot"], version=version,
                                      line=source_ref, verify=verify)
        predicate["evidence"] = write_evidence(output, coverage_path, document, digest, environment,
                                               snapshot=snapshot, gates=gates, tests=tests, regression=regression,
                                               now=time.time() if now is None else now)

    if environment.get("QUALITY_REPORTS"):
        if coverage_path is None:
            raise QualificationError("Quality reports require coverage evidence.")

        try:
            delivery = report_delivery.parse(environment["QUALITY_REPORTS"])
            jobs = run_jobs(api, repository, environment["GITHUB_RUN_ID"], attempt=delivery["attempt"])
            predicate["reports"] = report_delivery.collect(api, environment, version, delivery, jobs,
                                                            output / "evidence")
            predicate["reportProducer"] = {key: value for key, value in delivery.items() if key != "reports"}
        except reports.ReportError as error:
            raise QualificationError(str(error)) from error

    attestation.write_predicate(output / "snapshot.json", snapshot)
    attestation.write_predicate(output / "qualification.json", predicate)
    return {"tree": tree, "subject": str(subject), "gates": len(gates), "testProjects": len(tests),
            "evidence": "evidence" in predicate}
