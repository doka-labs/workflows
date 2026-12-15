"""Release flow: preflight, candidate in a draft release, signed tag, NuGet publication and immutable release.

One workflow run per version. A later run of the same version finds the
valid draft in the preflight and continues with publication, so long test runs
do not repeat. The checks are the union of those of MySql, SafeMigrations and
NestedSet; each names its origin.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
import time
from datetime import date
from pathlib import Path
from urllib.parse import quote

from tools.coverage import coverage
from tools.coverage import evidence as coverage_evidence
from tools.quality_dashboard import quality, reports
from tools.release_lines import attestation, qualification
from tools.release_lines import policy as policies
from tools.release_lines.coordinator import (
    observe_authority,
    protected_head,
    read_source,
)
from tools.release_lines.github import GitHubError
from tools.release_publication import nuget, packages

CANDIDATE = "candidate.json"
NOTES = "release-notes.md"
PROBES = "symbol-probes.json"
ALLOWED_SIGNERS = ".github/allowed_signers"
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
EVIDENCE_HANDOFF = "evidence.json"
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
# WHY: Every Doka repository uses the Keep a Changelog heading "## [X.Y.Z] - YYYY-MM-DD".
# https://keepachangelog.com/en/1.1.0/
HEADING = re.compile(r"^## \[(?P<version>[^\]]+)\] - (?P<date>[0-9]{4}-[0-9]{2}-[0-9]{2})[ \t]*$", re.MULTILINE)
WILDCARD = re.compile(r"[*?\[]")
LINK_REFERENCES = re.compile(r"(?:^\[[^\]\n]+\]: \S+[ \t]*(?:\n|\Z)|^[ \t]*\n)+\Z", re.MULTILINE)


class PublicationError(RuntimeError):
    """A release step cannot prove that it acts on the qualified candidate under current authority."""


class ReleaseInventoryError(PublicationError):
    """The published release holds other assets than the candidate; retrying cannot change that."""


def require(condition: bool, message: str) -> None:
    """Raise a publication error when a condition does not hold."""
    if not condition:
        raise PublicationError(message)


def run(command: list[str], *, cwd: Path | None = None, timeout: int = 300) -> str:
    """Run a command and return its output; a failure names the command, never its output."""
    completed = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)
    require(completed.returncode == 0, f"Command failed: {' '.join(command[:3])}")
    return completed.stdout


def read_json(path: Path) -> dict:
    """Read a bounded regular JSON object and reject duplicate keys (all three repositories)."""
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_MANIFEST_BYTES,
            f"{path.name} must be a regular file of at most 16 MiB.")

    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, f"{path.name} repeats the key {key}.")
            result[key] = value

        return result

    try:
        value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    except ValueError as error:
        raise PublicationError(f"{path.name} is not valid JSON.") from error

    require(isinstance(value, dict), f"{path.name} must hold a JSON object.")
    return value


def require_schema_version(document: dict, path: Path) -> None:
    """Require the same integer schema version for a candidate and its handoffs."""
    require(isinstance(document, dict) and coverage.schema_version_one(document.get("schemaVersion")),
            f"{path.name} requires integer schemaVersion 1.")


def read_release_document(path: Path) -> dict:
    """Read a versioned candidate, symbol probe or handoff document before consuming its entries."""
    document = read_json(path)
    require_schema_version(document, path)

    return document


def release_notes(root: Path, version: str) -> str:
    """Return the notes of the version's single dated changelog section."""
    text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    headings = [match for match in HEADING.finditer(text) if match["version"] == version]
    require(len(headings) == 1, f"CHANGELOG.md needs exactly one dated section for {version}.")
    match = headings[0]
    try:
        date.fromisoformat(match["date"])
    except ValueError as error:
        raise PublicationError(f"CHANGELOG.md has an invalid date for {version}.") from error

    following = re.search(r"^## ", text[match.end():], re.MULTILINE)
    body = text[match.end():match.end() + following.start() if following else len(text)]
    # WHY: Keep a Changelog ends the file with link reference definitions, which follow the oldest version's section;
    # they link the headings and are not notes. https://keepachangelog.com/en/1.1.0/
    body = LINK_REFERENCES.sub("", body).strip()
    require(bool(body), f"CHANGELOG.md has no notes for {version}.")
    return f"# {version}\n\n{body}\n"


def require_release_workflow(policy: dict, environment: dict) -> None:
    """Require the run to come from the release workflow the policy names (MySql, SafeMigrations)."""
    expected = f"{policy['repository']}/{policy['release']['workflowPath']}@{environment.get('GITHUB_REF')}"
    require(environment.get("GITHUB_WORKFLOW_REF") == expected,
            f"Releases run only from {policy['release']['workflowPath']}.")


def release_for(api, repository: str, tag: str) -> dict | None:
    """Return the single release, draft or published, that carries the tag name."""
    # WHY: "Only users with push access will receive listings for draft releases", so the job token needs
    # contents: write to see a draft. https://docs.github.com/en/rest/releases/releases#list-releases
    found = []
    for page in range(1, 101):
        entries = api.request(f"repos/{repository}/releases?per_page=100&page={page}")
        require(isinstance(entries, list), "The release listing is invalid.")
        found.extend(entry for entry in entries if entry.get("tag_name") == tag)
        if len(entries) < 100:
            break

    require(len(found) <= 1, f"More than one release claims {tag}.")
    return found[0] if found else None


def release_assets(api, repository: str, release: dict) -> dict[str, dict]:
    """Return the assets of a release by name."""
    assets = {}
    ids = set()

    # WHY: GitHub allows 1000 assets and serves at most 100 per page. Ten full pages are valid.
    # Read the terminating page even at the limit so a failed request or an extra asset cannot go unnoticed.
    # https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases#storage-and-bandwidth-quotas
    # https://docs.github.com/en/rest/releases/assets#list-release-assets
    page = 1
    while True:
        entries = api.request(f"repos/{repository}/releases/{release['id']}/assets?per_page=100&page={page}")
        require(isinstance(entries, list) and len(entries) <= 100, "The release asset listing is invalid.")
        require(len(assets) + len(entries) <= 1000, "The release has more than 1000 assets.")

        for entry in entries:
            require(isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"],
                    "The release asset has no name.")
            require(entry.get("name") not in assets, f"The release has the asset {entry.get('name')} twice.")

            # WHY: Downloads address numeric IDs, so two names must never share one remote resource (MySql
            # verify_release_assets).
            require(type(entry.get("id")) is int and entry["id"] not in ids,
                    f"The release asset {entry.get('name')} has no unique ID.")
            ids.add(entry["id"])
            assets[entry["name"]] = entry

        if len(entries) < 100:
            return assets

        page += 1


def asset_bytes(repository: str, asset: dict) -> bytes:
    """Download one release asset by ID; drafts included, the size must match."""
    # WHY: GET /releases/tags/{tag} does not return drafts, and a draft has no tag yet; the authenticated release
    # list and the asset endpoint with Accept: application/octet-stream do.
    # https://docs.github.com/en/rest/releases/assets
    data = subprocess.run(["gh", "api", "-H", "Accept: application/octet-stream",
                           f"repos/{repository}/releases/assets/{asset['id']}"], capture_output=True, timeout=600,
                          check=False)
    require(data.returncode == 0 and len(data.stdout) == asset.get("size"), f"Cannot download {asset.get('name')}.")
    return data.stdout


def draft_asset_problems(repository: str, assets: dict[str, dict], expected: dict[str, str]) -> list[str]:
    """Name every asset that is missing, unexpected, unfinished or other bytes than the expected digest."""
    problems = sorted(set(expected) ^ set(assets))
    for name, digest in expected.items():
        asset = assets.get(name)
        if asset is None:
            continue

        # WHY: An asset that is not uploaded, such as a starter asset after an upstream failure, has no bytes to
        # download, so its state is checked first. GitHub reports each asset's digest as "sha256:<hex>"; without one
        # the bytes are hashed here. https://docs.github.com/en/rest/releases/assets
        if asset.get("state") != "uploaded":
            problems.append(name)
            continue

        actual = asset.get("digest") or f"sha256:{hashlib.sha256(asset_bytes(repository, asset)).hexdigest()}"
        if actual != f"sha256:{digest}":
            problems.append(name)

    return problems


def require_complete_draft(api, repository: str, release: dict, *, verify=attestation.verify) -> None:
    """Require a draft that a resumed run can publish: the publish job's own candidate verification passes."""
    assets = release_assets(api, repository, release)
    data = asset_bytes(repository, assets[CANDIDATE])
    manifest = json.loads(data)
    expected = {**expected_assets(manifest), CANDIDATE: hashlib.sha256(data).hexdigest()}
    problems = draft_asset_problems(repository, assets, expected)
    # WHY: A resumed run skips the candidate jobs, so a draft they did not finish could never be published; a new
    # build would produce other bytes than the staged ones, which stage refuses.
    hint = "re-run the failed candidate jobs of its run, or delete the draft and start a new run"
    require(not problems, f"The draft of {release.get('tag_name')} is incomplete ({', '.join(problems)}); {hint}.")
    # WHY: An SBOM attestation of the same package digest from an earlier attempt can carry another SBOM; only the
    # check publish runs (exact SBOM content, provenance, qualification) proves the draft publishable.
    with tempfile.TemporaryDirectory(prefix="preflight-draft-") as directory:
        for name, asset in assets.items():
            (Path(directory) / name).write_bytes(data if name == CANDIDATE else asset_bytes(repository, asset))

        try:
            verify_candidate(repository, Path(directory), verify=verify)
        except (PublicationError, GitHubError, nuget.NuGetError) as error:
            raise PublicationError(f"The draft of {release.get('tag_name')} cannot be published ({error}); "
                                   f"{hint}.") from error


def tag_exists(api, repository: str, tag: str) -> bool:
    """Return whether the tag exists on GitHub."""
    try:
        api.request(f"repos/{repository}/git/ref/tags/{quote(tag, safe='')}")
    except GitHubError as error:
        if error.code == "github_http_error" and error.http_status == 404:
            return False

        raise

    return True


def tags_on_commit(root: Path, commit: str) -> list[str]:
    """Return the remote tags that point to a commit, annotated or lightweight."""
    tags = set()
    for line in run(["git", "-C", str(root), "ls-remote", "--tags", "origin"]).splitlines():
        sha, _, ref = line.partition("\t")
        if sha == commit and ref.startswith("refs/tags/"):
            tags.add(ref.removeprefix("refs/tags/").removesuffix("^{}"))

    return sorted(tags)


def preflight(api, environment: dict, root: Path, *, version: str, qualification_only: bool,
              fetcher=nuget.fetch) -> dict:
    """Check intent, line, version, notes and the tag; report whether a valid draft lets the run resume."""
    repository, source_ref = environment["GITHUB_REPOSITORY"], environment["GITHUB_REF"]
    require(environment.get("GITHUB_EVENT_NAME") == "workflow_dispatch", "Releases start by workflow_dispatch.")
    authority = observe_authority(api, repository)
    policy = authority["policy"]
    require_release_workflow(policy, environment)
    policies.select_line(policy, source_ref, version, purpose="qualification" if qualification_only else "publication")
    commit = environment.get("GITHUB_SHA")
    require(commit == protected_head(api, repository, source_ref),
            f"The run is not on the current head of {source_ref}.")
    release_notes(root, version)
    tag = f"v{version}"
    release = release_for(api, repository, tag)
    if release is not None:
        require(not qualification_only, f"{tag} already has a release; qualify another version.")
        require(CANDIDATE in release_assets(api, repository, release),
                f"The release of {tag} has no {CANDIDATE}; delete the draft to start over.")
        if release.get("draft") is True:
            require_complete_draft(api, repository, release)

        return {"resume": True, "tag": tag}

    require(not tag_exists(api, repository, tag), f"{tag} exists without a release; it cannot become a candidate.")
    # WHY: A commit that already carries another release tag was released or prepared before (MySql, SafeMigrations
    # and NestedSet).
    others = tags_on_commit(root, commit)
    require(not others, f"{commit} already carries the tags {', '.join(others)}.")
    # WHY: Proving the version unused before the long test runs avoids wasting them (NestedSet's preflight).
    states = nuget.unused(policy["release"]["packages"], version, fetcher=fetcher)
    taken = sorted(name for name, state in states.items() if state != "absent")
    require(not taken, f"{version} is already on nuget.org for {', '.join(taken)}.")
    return {"resume": False, "tag": tag}


def check_packages(policy: dict, root: Path, directory: Path, version: str, repository: str, commit: str,
                   probes: Path) -> tuple[list[dict], list[dict]]:
    """Check identity, source binding, frameworks and Portable PDB probes of the built packages.

    The pull request package check and the candidate run the same checks, so a package problem shows up in the
    pull request instead of first at a release.
    """
    from tools.release_lines.toolchain import target_frameworks

    inventory = packages.inventory(directory, version, repository, commit,
                                   target_frameworks(root, policy["toolchain"]["coupling"]),
                                   policy["release"]["metadata"], policy["release"]["packageRules"])
    require({item["id"] for item in inventory} == set(policy["release"]["packages"]),
            "The built packages differ from release.packages of the release policy.")

    symbols = read_release_document(probes)["probes"]
    nuget.validate_symbol_probes(symbols)
    require({probe["package"] for probe in symbols} == {item["nupkg"] for item in inventory},
            "Every package needs its Portable PDB probes.")

    return inventory, symbols


def bound_evidence(qualification: dict) -> dict[str, str]:
    """Return the evidence files the qualification attested, by asset name with their SHA-256; none before 0.8."""
    # WHY: Qualifications from workflows 0.8.0 on name the evidence of a repository with a quality dashboard;
    # earlier ones and repositories without a dashboard have no such field and stay publishable as they were, as
    # for the validated archives (require_validated_archives).
    value = qualification.get("evidence")
    if value is None:
        return {}

    require(isinstance(value, dict) and set(value) == set(quality.ASSETS)
            and all(isinstance(digest, str) and SHA256.fullmatch(digest) is not None for digest in value.values()),
            "The release qualification names its evidence files in an unknown form.")
    return dict(value)


def bound_reports(document: dict) -> dict[str, str]:
    """Validate report names before using them as paths, even on a resumed draft."""
    try:
        return reports.bindings(document)
    except reports.ReportError as error:
        raise PublicationError(str(error)) from error


def require_evidence(manifest: dict, qualification: dict, directory: Path) -> None:
    """Require the candidate's evidence files to be the ones its qualification attested, for this candidate."""
    bound = bound_evidence(qualification)
    require(manifest.get("evidence", {}) == bound, "The evidence files of the candidate differ from the ones its "
                                                    "qualification attested.")
    # WHY: Equal file digests alone would still allow swapping two report IDs.
    # Require the complete mapping signed by qualification, including absence.
    require(manifest.get("reports", []) == qualification.get("reports", []),
            "The candidate reports differ from the qualified reports.")
    report_files = bound_reports(manifest)

    if not bound:
        return

    for name, digest in {**bound, **report_files}.items():
        require((directory / name).is_file() and not (directory / name).is_symlink()
                and packages.sha256(directory / name) == digest, f"{name} differs from the qualified evidence.")

    # WHY: The digests prove the bytes; reading them proves that they are evidence of this candidate and that the
    # quality evidence names exactly this coverage evidence, so a reader of the release never pairs two files of
    # different candidates.
    try:
        measured = coverage_evidence.parse((directory / quality.COVERAGE_ASSET).read_bytes())
        report = quality.parse((directory / quality.QUALITY_ASSET).read_bytes())
    except coverage.CoverageError as error:
        raise PublicationError(f"The evidence of the candidate is invalid: {error}") from error

    for document in (measured, report):
        identity = document["identity"]
        require((identity["repository"], identity["commit"], identity["tree"], identity["releaseVersion"])
                == (manifest["repository"], manifest["commit"], manifest["tree"], manifest["version"]),
                "The evidence belongs to another candidate.")

    require(report["coverage"]["sha256"] == bound[quality.COVERAGE_ASSET]
            and report["identity"]["releaseLine"] == manifest["sourceRef"]
            and report["identity"]["qualificationOnly"] is False,
            "The quality evidence does not belong to this publishable candidate.")


def candidate(api, environment: dict, root: Path, *, version: str, directory: Path, probes: Path,
              output: Path, evidence: Path | None = None) -> dict:
    """Check the built packages and SBOMs of the qualified commit and write the candidate assets."""
    repository, source_ref, commit = (environment["GITHUB_REPOSITORY"], environment["GITHUB_REF"],
                                      environment["GITHUB_SHA"])
    policy = observe_authority(api, repository)["policy"]
    require_release_workflow(policy, environment)
    policies.select_line(policy, source_ref, version, purpose="qualification")
    inventory, symbols = check_packages(policy, root, directory, version, repository, commit, probes)
    tree = run(["git", "-C", str(root), "rev-parse", f"{commit}^{{tree}}"]).strip()
    qualification = run_qualification({"repository": repository, "commit": commit, "sourceRef": source_ref,
                                       "tree": tree, "version": version},
                                      int(environment["GITHUB_RUN_ID"]), int(environment["GITHUB_RUN_ATTEMPT"]))
    require_validated_archives(qualification, inventory, required=True)
    states = nuget.availability(directory, inventory)
    require(all(state["state"] == "absent" for state in states),
            "A package version is already on nuget.org; a new candidate needs an unused version.")
    sboms = {}
    for item in inventory:
        path = directory / f"{item['id']}.spdx.json"
        spdx_version = read_json(path).get("spdxVersion", "")
        require(re.fullmatch(r"SPDX-[0-9]+\.[0-9]+", spdx_version) is not None, f"{path.name} is not an SPDX document.")
        # WHY: actions/attest names SPDX attestations https://spdx.dev/Document/v<version of spdxVersion> and
        # uses the SBOM itself as the predicate (src/sbom.ts of v4.2.2).
        sboms[path.name] = {"sha256": packages.sha256(path), "package": item["nupkg"],
                            "predicateType": f"https://spdx.dev/Document/v{spdx_version.split('-', 1)[1]}"}

    output.mkdir(parents=True, exist_ok=True)
    (output / NOTES).write_text(release_notes(root, version), encoding="utf-8")
    (output / PROBES).write_bytes(probes.read_bytes())
    manifest = {"schemaVersion": 1, "repository": repository, "version": version, "tag": f"v{version}",
                "sourceRef": source_ref, "commit": commit,
                "tree": tree,
                "packages": inventory, "symbols": symbols, "sboms": sboms,
                "notesSha256": packages.sha256(output / NOTES), "probesSha256": packages.sha256(output / PROBES)}
    # WHY: The manifest names the evidence only when the qualification attested some, so the manifest of a
    # repository without a dashboard keeps the form every earlier reader expects.
    report_files = bound_reports(qualification)
    bound = bound_evidence(qualification)
    if bound:
        require(evidence is not None, "The qualification attested evidence files; the candidate needs them.")
        manifest["evidence"] = bound
        for name in bound:
            require((evidence / name).is_file(), f"The evidence file {name} is missing.")
            (output / name).write_bytes((evidence / name).read_bytes())

        if report_files:
            manifest["reports"] = qualification["reports"]
            expected_assets(manifest)

            try:
                reports.unpack(evidence / reports.BUNDLE, report_files, output)
            except reports.ReportError as error:
                raise PublicationError(str(error)) from error

        require_evidence(manifest, qualification, output)

    (output / CANDIDATE).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="ascii")
    for path in [*directory.glob("*.nupkg"), *directory.glob("*.snupkg"), *(directory / name for name in sboms)]:
        (output / path.name).write_bytes(path.read_bytes())

    return manifest


def write_evidence_handoff(manifest: dict, directory: Path, path: Path) -> None:
    """Write the candidate's evidence files into one JSON file for the stage job; empty without evidence."""
    # WHY: The stage job runs on another runner and must upload exactly the qualified bytes. The file is written
    # for every candidate, so the upload step names one fixed path whether or not the repository has evidence;
    # the evidence is ASCII JSON, so it travels as text like the SBOMs (write_sbom_handoff).
    files = {name: (directory / name).read_text(encoding="ascii") for name in manifest.get("evidence", {})}
    document = {"schemaVersion": 1, "files": files}

    if report_files := bound_reports(manifest):
        document["reports"] = {name: reports.encode((directory / name).read_bytes()) for name in report_files}

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, sort_keys=True) + "\n", encoding="ascii")


def write_sbom_handoff(manifest: dict, directory: Path, path: Path) -> None:
    """Write the candidate's SBOMs and the digests of their packages into one JSON file for the SBOM jobs."""
    # WHY: The SBOM jobs run on other runners. Artifact uploads of this repository are single named text files
    # (tools/repository_checks/artifact_uploads.py), so the SBOMs travel as one JSON file and the packages, which
    # are the subjects, come from the caller's packages artifact the candidate was built from.
    handoff = {"schemaVersion": 1, "packages": {}}
    for name, sbom in manifest["sboms"].items():
        package = next(item for item in manifest["packages"] if item["nupkg"] == sbom["package"])
        handoff["packages"][package["id"]] = {"nupkg": package["nupkg"], "nupkgSha256": package["nupkgSha256"],
                                              "sbomName": name, "sbomSha256": sbom["sha256"],
                                              "sbom": (directory / name).read_text(encoding="utf-8")}

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(handoff, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def extract_sbom(handoff_path: Path, package_id: str, directory: Path) -> Path:
    """Write one package's SBOM next to its package; both must equal the candidate's digests."""
    handoff = read_release_document(handoff_path)
    require(package_id in handoff.get("packages", {}), f"The SBOM handoff has no entry for {package_id}.")

    entry = handoff["packages"][package_id]
    require(packages.sha256(directory / entry["nupkg"]) == entry["nupkgSha256"],
            f"{entry['nupkg']} differs from the candidate.")
    path = directory / entry["sbomName"]
    path.write_text(entry["sbom"], encoding="utf-8")
    require(packages.sha256(path) == entry["sbomSha256"], f"{path.name} differs from the candidate.")
    return path


def assemble_candidate(handoff: Path, package_dir: Path, output: Path) -> list[str]:
    """Rebuild the candidate directory from the text handoff and the packages artifact, byte for byte."""
    # WHY: The handoff carries only text files, as every upload of this repository does (artifact_uploads); the
    # packages come from the product's packages artifact, and each file must have the digest the attested
    # manifest names, so the stage uploads exactly the candidate the candidate job attested.
    manifest = read_release_document(handoff / "candidate" / CANDIDATE)
    expected = expected_assets(manifest)

    output.mkdir(parents=True, exist_ok=True)
    for name in (CANDIDATE, NOTES, PROBES):
        (output / name).write_bytes((handoff / "candidate" / name).read_bytes())

    for package in manifest["packages"]:
        for name in (package["nupkg"], package["snupkg"]):
            (output / name).write_bytes((package_dir / name).read_bytes())

        extract_sbom(handoff / "sbom-handoff" / "sboms.json", package["id"], output)

    if manifest.get("evidence"):
        # WHY: The evidence of a large product exceeds the bound of read_json, which is sized for manifests; the
        # coverage evidence has its own bound, and the digests below prove the content.
        path = handoff / "evidence-handoff" / EVIDENCE_HANDOFF
        require(path.is_file() and path.stat().st_size <= 2 * coverage_evidence.MAX_BYTES,
                "The evidence handoff is missing or too large.")
        document = json.loads(path.read_text(encoding="ascii"))
        require_schema_version(document, path)

        files = document.get("files", {})
        for name in manifest["evidence"]:
            require(isinstance(files.get(name), str), f"The evidence handoff has no {name}.")
            (output / name).write_text(files[name], encoding="ascii")

        # WHY: Stage has no dependency on the producer job or its retention.
        # A retry reconstructs only the bytes the candidate job verified.
        try:
            reports.restore(document.get("reports", {}), bound_reports(manifest), output)
        except reports.ReportError as error:
            raise PublicationError(str(error)) from error

    changed = sorted(name for name, digest in expected.items() if packages.sha256(output / name) != digest)
    require(not changed, f"The handoff does not hold the attested candidate: {', '.join(changed)}.")
    return sorted([*expected, CANDIDATE])


def expected_assets(manifest: dict) -> dict[str, str]:
    """Return every asset name of the candidate besides the manifest, with its SHA-256.

    The asset set of MySql, SafeMigrations and NestedSet.
    """
    result = {NOTES: manifest["notesSha256"], PROBES: manifest["probesSha256"]}
    for package in manifest["packages"]:
        result[package["nupkg"]] = package["nupkgSha256"]
        result[package["snupkg"]] = package["snupkgSha256"]

    result.update({name: sbom["sha256"] for name, sbom in manifest["sboms"].items()})
    # WHY: Manifests from workflows 0.8.0 on name the evidence files of a repository with a quality dashboard;
    # only the two known names are assets, so a manifest cannot add a file of another name through this field.
    evidence = manifest.get("evidence", {})
    require(isinstance(evidence, dict) and (not evidence or set(evidence) == set(quality.ASSETS)),
            "The candidate manifest names its evidence files in an unknown form.")
    result.update(evidence)

    report_files = bound_reports(manifest)
    require(not result.keys() & report_files.keys(), "A report collides with another candidate asset.")
    result.update(report_files)

    return result


def require_release_metadata(release: dict, manifest: dict, notes: str) -> None:
    """Require title, notes and prerelease flag of the release to match the candidate.

    The rule of MySql, SafeMigrations and NestedSet.
    """
    prerelease = policies.parse_version(manifest["version"]).is_prerelease
    require(release.get("name") == manifest["tag"] and release.get("body") == notes
            and release.get("prerelease") is prerelease,
            f"The release of {manifest['tag']} has another title, notes or prerelease flag than the candidate.")


def await_release(api, repository: str, tag: str, *, attempts: int, sleep) -> dict:
    """Return the release of the tag once GitHub lists it; fail when it stays invisible for the whole budget."""
    for attempt in range(attempts):
        release = release_for(api, repository, tag)
        if release is not None:
            return release

        require(attempt + 1 < attempts, f"The new draft of {tag} did not become visible in time.")
        sleep(10)

    raise PublicationError(f"The new draft of {tag} did not become visible in time.")


def stage(api, repository: str, directory: Path, *, attempts: int = 30, sleep=time.sleep) -> dict:
    """Create the draft if missing and upload only missing assets; never replace an uploaded asset.

    NestedSet's stage with MySql's asset reconciliation and SafeMigrations' wait for a new draft.
    """
    manifest = read_release_document(directory / CANDIDATE)
    expected = {**expected_assets(manifest), CANDIDATE: packages.sha256(directory / CANDIDATE)}
    tag = manifest["tag"]
    release = release_for(api, repository, tag)
    if release is None:
        command = ["gh", "release", "create", tag, "--repo", repository, "--draft", "--target", manifest["commit"],
                   "--title", tag, "--notes-file", str(directory / NOTES)]
        if policies.parse_version(manifest["version"]).is_prerelease:
            command.append("--prerelease")

        run(command)
        # WHY: The release list can lag behind a release that was just created; run 46083572475 of Doka.Tabular
        # failed because the draft was not listed right after "gh release create". SafeMigrations waits for it
        # within a fixed budget (wait_for_release_visibility, 30 attempts of 10 seconds) instead of failing.
        release = await_release(api, repository, tag, attempts=attempts, sleep=sleep)

    require(release.get("draft") is True, f"{tag} is already published; it cannot be staged again.")
    require_release_metadata(release, manifest, (directory / NOTES).read_text(encoding="utf-8"))
    present = release_assets(api, repository, release)
    unexpected = sorted(set(present) - set(expected))
    require(not unexpected, f"The draft of {tag} has unexpected assets: {', '.join(unexpected)}.")
    uploaded = {name: asset for name, asset in present.items() if asset.get("state") == "uploaded"}
    # WHY: An uploaded asset is never deleted, as in MySql's reconcile_draft_assets. A listing that lags can omit
    # candidate.json, the last upload, from a complete draft; deleting differing assets then replaced an SBOM of the
    # complete candidate and left its manifest naming removed bytes. A rerun builds other SBOMs, because sbom-tool
    # writes a namespace ".../<packageName>/<packageVersion>/<new-guid>" into every SBOM, so an earlier attempt's
    # differing asset stops the stage; the remedy is a new draft.
    # https://github.com/microsoft/sbom-tool/blob/v4.1.5/README.md
    for name, asset in uploaded.items():
        # WHY: GitHub reports each asset's digest as "sha256:<hex>" (NestedSet v10.4.0: candidate.json digest
        # sha256:23dd49fe...); the documentation only names the field ("digest: string or null"). Without a digest
        # the size cannot tell two SBOMs apart, so the bytes are downloaded and hashed, as before publishing.
        # https://docs.github.com/en/rest/releases/assets
        require(not draft_asset_problems(repository, {name: asset}, {name: expected[name]}),
                f"The asset {name} of the draft differs from the candidate; delete the draft and start a new run.")

    # WHY: "When an upstream failure occurs, you will receive a 502 Bad Gateway status. This may leave an empty asset
    # with a state of starter. It can be safely deleted." Only such empty starters are deleted, and only after every
    # uploaded asset matched; any other state stops the stage (MySql reconcile_draft_assets).
    # https://docs.github.com/en/rest/releases/assets
    unfinished = {name: asset for name, asset in present.items() if name not in uploaded}
    for name, asset in unfinished.items():
        require(asset.get("state") == "starter" and asset.get("size") == 0,
                f"The asset {name} of the draft is neither uploaded nor an empty starter; delete the draft and start "
                "a new run.")

    for asset in unfinished.values():
        api.request(f"repos/{repository}/releases/assets/{asset['id']}", "DELETE")

    missing = sorted(set(expected) - set(uploaded), key=lambda name: (name == CANDIDATE, name))
    for name in missing:
        require(packages.sha256(directory / name) == expected[name], f"{name} changed before its upload.")
        run(["gh", "release", "upload", tag, str(directory / name), "--repo", repository])

    return {"tag": tag, "uploaded": missing}


def download_candidate(api, repository: str, tag: str, output: Path) -> list[str]:
    """Download every asset of the tag's release, including a draft, by release ID."""
    release = release_for(api, repository, tag)
    require(release is not None, f"No release or draft for {tag}.")
    output.mkdir(parents=True, exist_ok=True)
    names = []
    for name, asset in sorted(release_assets(api, repository, release).items()):
        require(re.fullmatch(r"[A-Za-z0-9._+-]+", name) is not None, f"Unexpected asset name {name!r}.")
        (output / name).write_bytes(asset_bytes(repository, asset))
        names.append(name)

    return names


def verify_candidate(repository: str, directory: Path, *, verify=attestation.verify) -> dict:
    """Verify the downloaded candidate assets byte for byte and against their attestations."""
    manifest = read_release_document(directory / CANDIDATE)
    require(manifest.get("repository") == repository, "The candidate manifest belongs to another repository.")

    expected = expected_assets(manifest)
    present = {path.name for path in directory.iterdir() if path.is_file()} - {CANDIDATE}
    # WHY: The draft stays editable until it is published; exactly the expected assets with exactly their digests
    # may be published (MySql, SafeMigrations and NestedSet).
    require(present == set(expected), "The candidate assets differ from the manifest: "
                                      f"{', '.join(sorted(present ^ set(expected)))}.")
    for name, digest in expected.items():
        require(not (directory / name).is_symlink() and packages.sha256(directory / name) == digest,
                f"{name} differs from the candidate manifest.")

    probes = read_release_document(directory / PROBES)
    require(probes.get("probes") == manifest["symbols"], "The symbol probes differ.")
    nuget.validate_symbol_probes(manifest["symbols"])
    source = {"source_digest": manifest["commit"], "source_ref": manifest["sourceRef"]}
    # WHY: The provenance must cover every package with its digest and come from the candidate's commit and line
    # (MySql, SafeMigrations and NestedSet); only the release-candidate workflow of this repository signs it.
    provenance = verify(directory / CANDIDATE, repository, attestation.SLSA_PROVENANCE, **source)
    origin = attestation.latest(provenance)
    subjects = origin["subjects"]
    for package in manifest["packages"]:
        for kind in ("nupkg", "snupkg"):
            require(subjects.get(package[kind]) == package[f"{kind}Sha256"],
                    f"The provenance does not cover {package[kind]}.")

    # WHY: Each SBOM attestation must carry exactly the SBOM of the candidate (NestedSet).
    for name, sbom in manifest["sboms"].items():
        attested = verify(directory / sbom["package"], repository, sbom["predicateType"],
                          signer=attestation.SIGNERS[attestation.SLSA_PROVENANCE], **source)
        require(any(item["predicate"] == read_json(directory / name) for item in attested),
                f"No SBOM attestation of {sbom['package']} equals {name}.")

    manifest["qualification"] = run_qualification(manifest, origin["runId"], origin["attempt"], verify=verify)
    require_validated_archives(manifest["qualification"], manifest["packages"], required=False)
    require_evidence({name: value for name, value in manifest.items() if name != "qualification"},
                     manifest["qualification"], directory)
    return manifest


def run_qualification(manifest: dict, run_id: int, attempt: int, *, verify=attestation.verify) -> dict:
    """Return the release qualification that the candidate's own run attested for its commit and version."""
    source = {"source_digest": manifest["commit"], "source_ref": manifest["sourceRef"]}
    # WHY: A second dispatch can qualify the same commit and version without permitting publication. Use the
    # signed run identity of the candidate, allowing earlier attempts because re-runs reuse successful jobs.
    # https://docs.github.com/en/actions/concepts/security/artifact-attestations
    # https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs
    with tempfile.TemporaryDirectory(prefix="candidate-subject-") as subject_directory:
        subject = attestation.tree_subject(Path(subject_directory), manifest["tree"])
        qualified = [item for item in verify(subject, manifest["repository"], attestation.RELEASE_QUALIFICATION,
                                             **source)
                     if item["runId"] == run_id and item["attempt"] <= attempt
                     and item["predicate"].get("commit") == manifest["commit"]
                     and item["predicate"].get("version") == manifest["version"]]

    require(bool(qualified), f"No release qualification from candidate run {run_id} for "
                             f"{manifest['commit']} and {manifest['version']}.")
    # WHY: Several qualification jobs can attest the same version in one
    # attempt. REST ordering cannot decide whether a report was required.
    # Older attempts can legitimately differ after a full rerun.
    latest = attestation.latest(qualified)
    qualification = latest["predicate"]
    require(all(item["predicate"].get("reports") == qualification.get("reports")
                for item in qualified if item["attempt"] == latest["attempt"]),
            "Conflicting report bindings in the same qualification attempt.")
    require(qualification["snapshot"].get("qualificationOnly") is False,
            "A qualification-only candidate is never published.")
    return qualification


def require_validated_archives(qualification: dict, inventory: list[dict], *, required: bool) -> None:
    """Require the qualification to have validated exactly the candidate's archives when it records them."""
    # WHY: Qualifications from workflows 0.6.0 on record the archives they validated with the SDK's validator; a
    # new candidate needs that record. Candidates qualified before only recorded the projects, and stay
    # publishable as they were. https://learn.microsoft.com/dotnet/fundamentals/apicompat/global-tool
    validated = qualification.get("packageValidation")
    recorded = isinstance(validated, list) and any(isinstance(item, dict) and "sha256" in item for item in validated)
    if not recorded:
        require(not required, "The release qualification does not record the validated package archives.")
        return

    expected = {(item["id"], item["nupkg"], item["nupkgSha256"]) for item in inventory}
    actual = {(item.get("package"), item.get("nupkg"), item.get("sha256")) for item in validated
              if isinstance(item, dict)}
    require(len(validated) == len(expected) and actual == expected,
            "The validated package archives differ from the candidate's packages.")


def current_signers(api, repository: str, authority_commit: str) -> str:
    """Return the allowed signers of the current head of protected main, where the release policy comes from."""
    # WHY: A key removed from the list must stop counting at once, also for tags made before. MySql's completion reads
    # the signers "freshly" from the protected control commit, and SafeMigrations' finalize verifies the original tag
    # with the allowed-signers file of the current checkout, not of the original source; here every check does so.
    return read_source(api, repository, ALLOWED_SIGNERS, authority_commit).decode("utf-8")


def verify_signed_tag(api, root: Path, manifest: dict, signers: str) -> str:
    """Require an annotated SSH-signed tag on the candidate commit, verified locally and by GitHub (T1-T5, T7)."""
    repository, tag, commit = manifest["repository"], manifest["tag"], manifest["commit"]
    branch = manifest["sourceRef"].removeprefix("refs/heads/")
    run(["git", "-C", str(root), "fetch", "--no-tags", "origin", f"+refs/tags/{tag}:refs/tags/{tag}",
         f"+refs/heads/{branch}:refs/remotes/origin/{branch}"])
    require(not run(["git", "-C", str(root), "status", "--porcelain"]).strip(), "The checkout is not clean.")
    require(run(["git", "-C", str(root), "cat-file", "-t", f"refs/tags/{tag}"]).strip() == "tag",
            f"{tag} must be an annotated tag.")
    require(run(["git", "-C", str(root), "rev-parse", f"refs/tags/{tag}^{{commit}}"]).strip() == commit,
            f"{tag} does not point to the candidate commit.")
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".allowed_signers", delete=False) as stream:
        stream.write(signers)

    # WHY: git verify-tag checks SSH signatures against gpg.ssh.allowedSignersFile.
    # https://git-scm.com/docs/git-config#Documentation/git-config.txt-gpgsshallowedSignersFile
    run(["git", "-C", str(root), "-c", "gpg.format=ssh", "-c", f"gpg.ssh.allowedSignersFile={stream.name}",
         "verify-tag", tag])
    local = run(["git", "-C", str(root), "rev-parse", f"refs/tags/{tag}"]).strip()
    reference = api.request(f"repos/{repository}/git/ref/tags/{quote(tag, safe='')}")
    require(reference.get("object", {}).get("type") == "tag" and reference["object"].get("sha") == local,
            f"{tag} on GitHub is not the tag object verified locally.")
    remote = api.request(f"repos/{repository}/git/tags/{local}")
    verification = remote.get("verification", {})
    require(remote.get("object", {}).get("sha") == commit and verification.get("verified") is True
            and verification.get("reason") == "valid", f"GitHub does not verify the signature of {tag}.")
    # WHY: The commit must belong to the protected line, not only be a commit someone tagged. This needs the full
    # history, so the publish job checks out with fetch-depth 0.
    ancestor = subprocess.run(["git", "-C", str(root), "merge-base", "--is-ancestor", commit, f"origin/{branch}"],
                              capture_output=True, timeout=60, check=False)
    require(ancestor.returncode == 0, f"{commit} is not part of {manifest['sourceRef']}.")
    return local


def verify_publisher_environment(api, repository: str, policy: dict) -> None:
    """Check reviewers and exact protected branch grants on the environment named by the release policy."""
    environment_name = policy["release"]["environment"]
    base = f"repos/{repository}/environments/{quote(environment_name, safe='')}"
    value = api.request(base)
    branch_policy = value.get("deployment_branch_policy") or {}

    require(any(rule.get("type") == "required_reviewers" and rule.get("reviewers")
                for rule in value.get("protection_rules") or []),
            f"Environment {environment_name} has no required reviewers.")
    require(branch_policy.get("custom_branch_policies") is True and branch_policy.get("protected_branches") is False,
            f"Environment {environment_name} must grant selected branches only.")

    grants, total = [], None
    for page in range(1, 101):
        response = api.request(f"{base}/deployment-branch-policies?per_page=100&page={page}")
        entries = response.get("branch_policies") if isinstance(response, dict) else None
        require(isinstance(entries, list) and type(response.get("total_count")) is int,
                f"Environment {environment_name} has an invalid grant listing.")
        total = response["total_count"]
        grants.extend(entries)
        if len(entries) < 100:
            break

    require(len(grants) == total and all(grant.get("type") == "branch" and isinstance(grant.get("name"), str)
                                         and not WILDCARD.search(grant["name"]) for grant in grants),
            f"Environment {environment_name} must grant exact branch names only.")

    active = {line["sourceRef"] for line in policies.lines_for(policy, "publication")}
    require({f"refs/heads/{grant['name']}" for grant in grants} == active,
            f"Environment {environment_name} grants other branches than the active lines.")
    for source_ref in sorted(active):
        protected_head(api, repository, source_ref)


def authorize(api, environment: dict, root: Path, directory: Path, *, verify=attestation.verify) -> dict:
    """Recheck candidate bytes and attestations, authority, environment and signed tag; no writes."""
    repository = environment["GITHUB_REPOSITORY"]
    manifest = verify_candidate(repository, directory, verify=verify)
    authority = observe_authority(api, repository)
    policy = authority["policy"]
    require_release_workflow(policy, environment)
    policies.select_line(policy, manifest["sourceRef"], manifest["version"], purpose="publication")

    # WHY: The job does not request an OIDC token of its own; only NuGet/login does, as in MySql, SafeMigrations and
    # NestedSet. Its own request returned HTTP 400 in Tabular's first publication (run 45886213179). nuget.org
    # Trusted Publishing checks the environment claim at key issuance if its policy names an environment.
    # Reading that environment's reviewers and grants cannot establish which environment the job used.
    # https://learn.microsoft.com/en-us/nuget/nuget-org/trusted-publishing#required-token-claims
    # https://github.com/NuGet/NuGetGallery/blob/main/src/NuGetGallery.Services/Authentication/Federated/GitHubTokenPolicyValidator.cs
    verify_publisher_environment(api, repository, policy)

    signers = current_signers(api, repository, authority["commit"])
    manifest["tagObject"] = verify_signed_tag(api, root, manifest, signers)
    manifest["authorityCommit"] = authority["commit"]
    # WHY: Earlier admissions, from earlier attempts or runs, must name the same candidate and tag object; a
    # different one would mean two candidates for one version (MySql, SafeMigrations and NestedSet).
    earlier = (verify(directory / CANDIDATE, repository, attestation.RELEASE_ADMISSION,
                      signer=attestation.release_signer(policy))
               if attestation.exists(api, repository, directory / CANDIDATE, attestation.RELEASE_ADMISSION) else [])
    require_same_admissions(earlier, manifest)
    return manifest


def require_same_admissions(earlier: list[dict], manifest: dict) -> None:
    """Require every earlier admission of the version to name this tag object and candidate."""
    for item in earlier:
        require(all(item["predicate"].get(key) == manifest[key] for key in ("tagObject", "commit", "tree", "version")),
                "An earlier admission names another tag object or candidate for this version.")


def admission(manifest: dict, environment: dict) -> dict:
    """Return the predicate that records which candidate this run admitted, before any irreversible write."""
    return {"schemaVersion": 1, "repository": manifest["repository"], "version": manifest["version"],
            "tag": manifest["tag"], "tagObject": manifest["tagObject"], "commit": manifest["commit"],
            "tree": manifest["tree"], "authorityCommit": manifest["authorityCommit"],
            "runId": int(environment["GITHUB_RUN_ID"]), "attempt": int(environment["GITHUB_RUN_ATTEMPT"])}


def verified_tag_commit(api, repository: str, tag: str) -> str:
    """Return the commit of an annotated tag whose signature GitHub verifies."""
    reference = api.request(f"repos/{repository}/git/ref/tags/{quote(tag, safe='')}")
    require(reference.get("object", {}).get("type") == "tag", f"{tag} is not an annotated tag.")
    remote = api.request(f"repos/{repository}/git/tags/{reference['object']['sha']}")
    verification = remote.get("verification", {})
    require(verification.get("verified") is True and verification.get("reason") == "valid"
            and remote.get("object", {}).get("type") == "commit", f"GitHub does not verify the tag {tag}.")
    return remote["object"]["sha"]


def latest_flag(api, repository: str, version: str) -> bool:
    """Mark a release Latest only when it is a stable version strictly newer than the current Latest.

    The Latest rule of MySql, SafeMigrations and NestedSet.
    """
    if policies.parse_version(version).is_prerelease:
        return False

    try:
        current = api.request(f"repos/{repository}/releases/latest")
    except GitHubError as error:
        if error.code == "github_http_error" and error.http_status == 404:
            return True

        raise

    tag = current.get("tag_name", "")

    # WHY: The current Latest must be a complete, immutable, stable release with a verified annotated tag before a
    # comparison with it means anything (all three repositories).
    require(tag.startswith("v") and current.get("immutable") is True and current.get("draft") is False
            and current.get("prerelease") is False and not policies.parse_version(tag[1:]).is_prerelease,
            "The current Latest release is not an immutable stable release.")
    verified_tag_commit(api, repository, tag)

    # WHY: Without an explicit flag GitHub makes "the most recent non-prerelease, non-draft release, sorted by the
    # created_at attribute" Latest, so a maintenance release published later would replace a higher version.
    # https://docs.github.com/en/rest/releases/releases#get-the-latest-release
    return policies.compare_versions(version, tag[1:]) > 0


def verify_latest(api, repository: str, version: str) -> None:
    """Require Latest to have reached at least this stable version, including on a read-only rerun."""
    # WHY: A rerun has no make_latest request to inspect. Apply the same signed-tag comparison after every
    # publication: missing or older Latest still needs promotion, a newer line must keep Latest, and a
    # prerelease can never be Latest. https://docs.github.com/en/rest/releases/releases#get-the-latest-release
    require(not latest_flag(api, repository, version), f"GitHub Latest is missing or older than v{version}.")


def release_published(api, repository: str, manifest: dict) -> bool:
    """Return whether the candidate's GitHub release is published, which ends every write to nuget.org."""
    # WHY: The release is published only after the readback found every package and every Portable PDB on
    # nuget.org, so a 404 afterwards is the server's, not a missing upload; a run that resumes at a published release
    # writes nothing to nuget.org. https://learn.microsoft.com/nuget/api/package-base-address-resource
    release = release_for(api, repository, manifest["tag"])
    return release is not None and release.get("draft") is False


def pending_symbol_packages(api, repository: str, manifest: dict, selected: list[dict], *,
                            fetcher=nuget.fetch) -> list[dict]:
    """Return the selected packages whose symbol package still needs a push; none once the release is published."""
    # WHY: nuget.org would accept a symbol package again and replace the available one.
    # https://learn.microsoft.com/nuget/api/symbol-package-publish-resource
    if release_published(api, repository, manifest):
        return []

    return nuget.pending_symbols(selected, manifest["symbols"], fetcher=fetcher)


def check_publish_target(api, repository: str, manifest: dict, directory: Path) -> None:
    """Check, right before a NuGet credential is requested or a package is pushed, that the draft still waits."""
    release = release_for(api, repository, manifest["tag"])
    # WHY: A published release ends every write to nuget.org (release_published), and the release can be published
    # between the push lists and a push, so each write needs a draft confirmed right before it; a missing release
    # stops the push as well. https://docs.github.com/en/rest/releases/releases#update-a-release
    require(release is not None and release.get("draft") is True,
            f"{manifest['tag']} is no longer a draft; nothing is pushed to nuget.org.")
    require_release_metadata(release, manifest, (directory / NOTES).read_text(encoding="utf-8"))
    # WHY: An existing Latest can predate the repository's immutability setting. Resolve that policy check before
    # pushing any NuGet version, and resolve it again immediately before publication.
    # https://docs.github.com/en/code-security/how-tos/secure-your-supply-chain/establish-provenance-and-integrity/prevent-release-changes
    # https://learn.microsoft.com/en-us/nuget/nuget-org/policies/deleting-packages
    latest_flag(api, repository, manifest["version"])

    expected = {**expected_assets(manifest), CANDIDATE: packages.sha256(directory / CANDIDATE)}
    problems = draft_asset_problems(repository, release_assets(api, repository, release), expected)
    require(not problems, f"The release of {manifest['tag']} changed since verification: {', '.join(problems)}.")


def publish_release(api, repository: str, manifest: dict, directory: Path, *, attempts: int = 30,
                    sleep=time.sleep) -> dict:
    """Publish the draft, then require GitHub to report it immutable and to verify the release and every asset."""
    release = release_for(api, repository, manifest["tag"])
    require(release is not None, f"The draft of {manifest['tag']} is missing.")
    require_release_metadata(release, manifest, (directory / NOTES).read_text(encoding="utf-8"))
    expected = {**expected_assets(manifest), CANDIDATE: packages.sha256(directory / CANDIDATE)}

    if release.get("draft"):
        # WHY: The draft stays editable until it is published, and publishing an immutable release locks the assets
        # the draft holds at that moment, not the verified copy of this job. The current assets are compared right
        # before the edit; GitHub has no conditional edit, so verify-asset below still checks the result.
        # https://docs.github.com/en/code-security/supply-chain-security/understanding-your-software-supply-chain/immutable-releases
        # The Latest decision reads other releases, so it comes first and nothing lies between comparison and edit.
        promote = latest_flag(api, repository, manifest["version"])
        problems = draft_asset_problems(repository, release_assets(api, repository, release), expected)
        require(not problems, f"The draft of {manifest['tag']} changed since its verification: {', '.join(problems)}.")

        # WHY: The release is edited by its numeric ID; a tag-based edit "could address a replacement release
        # between inspection and mutation" (MySql publish_existing_release). make_latest "Defaults to true for
        # newly published releases", so it is always set explicitly. https://docs.github.com/en/rest/releases/releases
        api.request(f"repos/{repository}/releases/{release['id']}", "PATCH", {
            "draft": False, "prerelease": policies.parse_version(manifest["version"]).is_prerelease,
            "make_latest": "true" if promote else "false"})

    files = [directory / name for name in sorted({*expected_assets(manifest), CANDIDATE})]
    # WHY: Publishing an immutable release "automatically generates a release attestation"; it can appear after
    # the release itself, so verification is retried within a fixed budget (NestedSet's verify_immutable).
    # https://docs.github.com/en/code-security/supply-chain-security/understanding-your-software-supply-chain/immutable-releases
    for attempt in range(attempts):
        release = release_for(api, repository, manifest["tag"])
        if release and release.get("draft") is False and release.get("immutable") is True:
            try:
                run(["gh", "release", "verify", manifest["tag"], "--repo", repository])
                for path in files:
                    run(["gh", "release", "verify-asset", manifest["tag"], str(path), "--repo", repository])

                # WHY: verify-asset checks the named files only; an extra asset in the published release is found
                # by comparing the whole inventory, which an immutable release can no longer change.
                problems = draft_asset_problems(repository, release_assets(api, repository, release), expected)
                if problems:
                    raise ReleaseInventoryError(f"The release {manifest['tag']} holds other assets than the "
                                                f"candidate: {', '.join(problems)}.")

                break
            except ReleaseInventoryError:
                raise
            except PublicationError:
                pass

        require(attempt + 1 < attempts, f"{manifest['tag']} did not become an immutable, verified release in time.")
        sleep(10)

    verify_latest(api, repository, manifest["version"])

    return release


TAG_CHECK_DRAFT_ATTEMPTS = 6

TAG_READINESS_CHECKS = (
    "Changelog section", "Tag unused", "No other tag on the commit", "Version unused on nuget.org",
    "Draft holds this run's candidate", "Draft passes publish verification", "Allowed signers listed",
)


def tag_readiness(api, environment: dict, root: Path, version: str, *, fetcher=nuget.fetch,
                  verify=attestation.verify, sleep=time.sleep) -> dict:
    """Check, in the line's own release run, everything the signed tag needs before it may be created."""
    # WHY: The draft exists only in the run that built it, so its checks run there, with the workflows version the
    # line pins; pre_tag ran the other checks on the maintainer's machine before the run, and they are repeated
    # because the line or nuget.org can have changed since. Every check runs and reports OK or FAIL, also after a
    # failure (MySql eng/release/pre-tag-check.sh).
    repository, commit, tag = environment["GITHUB_REPOSITORY"], environment["GITHUB_SHA"], f"v{version}"
    checks: list[dict] = []
    state: dict = {}

    def check(subject: str, action, remedy: str, *needs: str) -> None:
        missing = [need for need in needs if need not in state]
        if missing:
            checks.append({"subject": subject, "ok": False, "detail": f"Not checked: needs {', '.join(missing)}."})
            return

        try:
            detail = action()
        except (PublicationError, GitHubError, policies.PolicyError, nuget.NuGetError, OSError, ValueError,
                KeyError) as error:
            checks.append({"subject": subject, "ok": False, "detail": f"{error} {remedy}".strip()})
            return

        checks.append({"subject": subject, "ok": True, "detail": detail or ""})

    def changelog() -> str:
        release_notes(root, version)
        return f"## [{version}]"

    def tag_unused() -> str:
        require(not tag_exists(api, repository, tag), f"{tag} already exists.")
        return tag

    def no_other_tag() -> str:
        others = tags_on_commit(root, commit)
        require(not others, f"{commit} already carries the tags {', '.join(others)}.")
        return ""

    def version_unused() -> str:
        names = observe_authority(api, repository)["policy"]["release"]["packages"]
        taken = sorted(name for name, found in nuget.unused(names, version, fetcher=fetcher).items()
                       if found != "absent")
        require(not taken, f"{version} is already on nuget.org for {', '.join(taken)}.")
        return ", ".join(names)

    def patiently(action):
        """Run a draft check again every 10 seconds while it fails, for up to a minute."""
        # WHY: The check starts about a second after the SBOM jobs attested (Doka.Tabular run 45886213179: SBOM done
        # 19:52:07, Tag check started 19:52:08) and reads the draft's listing and attestations through the API, while
        # MySql, SafeMigrations and NestedSet verify against the bundle the attesting job wrote. The whole check is
        # repeated, not a single lookup, so a lagging listing or an older attestation of the same package found
        # first cannot end it early; it only reads, so repeating it changes nothing. The job limit of 10 minutes
        # covers both draft checks.
        def attempt_all() -> str:
            for attempt in range(TAG_CHECK_DRAFT_ATTEMPTS):
                try:
                    return action()
                except (PublicationError, GitHubError, ValueError, KeyError):
                    if attempt + 1 == TAG_CHECK_DRAFT_ATTEMPTS:
                        raise

                    sleep(10)

            raise PublicationError("The draft check made no attempt.")

        return attempt_all

    def draft_candidate() -> str:
        release = release_for(api, repository, tag)
        require(release is not None and release.get("draft") is True, f"No draft release holds a candidate for {tag}.")
        # WHY: The tag must point at the commit the draft's candidate was built from (NestedSet).
        asset = release_assets(api, repository, release).get(CANDIDATE)
        require(asset is not None, f"The draft of {tag} has no {CANDIDATE}.")
        manifest = json.loads(asset_bytes(repository, asset))
        require(manifest.get("commit") == commit and manifest.get("version") == version,
                f"The draft's candidate was built from {manifest.get('commit')}, not from {commit}.")
        state["release"] = release
        return f"draft {release.get('id')}"

    def draft_verified() -> str:
        # WHY: Once pushed, a tag blocks a new candidate for its version (preflight refuses a tag without a release),
        # so the draft must already pass the verification the publish job runs: every asset, the provenance and
        # exactly the SBOMs attested.
        require_complete_draft(api, repository, state["release"], verify=verify)
        return ""

    def signers() -> str:
        # WHY: git verify-tag reads gpg.ssh.allowedSignersFile; a commit without a key there cannot get a tag that
        # the publish job accepts.
        # https://git-scm.com/docs/git-config#Documentation/git-config.txt-gpgsshallowedSignersFile
        authority = observe_authority(api, repository)
        lines = current_signers(api, repository, authority["commit"]).splitlines()
        keys = [line for line in lines if line.strip() and not line.lstrip().startswith("#")]
        require(bool(keys), f"{ALLOWED_SIGNERS} of main at {authority['commit']} lists no key.")
        return f"{len(keys)} keys"

    check("Changelog section", changelog, f"Add the section ## [{version}] - YYYY-MM-DD to CHANGELOG.md and merge it.")
    check("Tag unused", tag_unused, "Choose the next version.")
    check("No other tag on the commit", no_other_tag, "Release from a commit that carries no version tag.")
    check("Version unused on nuget.org", version_unused, "Choose the next version.")
    check("Draft holds this run's candidate", patiently(draft_candidate),
          "Re-run this job; if the draft stays incomplete, delete it and start a new run.")
    check("Draft passes publish verification", patiently(draft_verified),
          "Delete the draft and start the candidate again.", "release")
    check("Allowed signers listed", signers, f"Add the maintainer's public key to {ALLOWED_SIGNERS} on main.")
    # WHY: A run that reports fewer checks than it performs has not answered the question, whatever it printed.
    require([item["subject"] for item in checks] == list(TAG_READINESS_CHECKS), "The tag check did not complete.")
    return {"repository": repository, "tag": tag, "commit": commit, "checks": checks,
            "failures": sum(not item["ok"] for item in checks)}


def repository_of(root: Path) -> str:
    """Return owner/name of the checkout's origin on GitHub."""
    url = run(["git", "-C", str(root), "remote", "get-url", "origin"]).strip()
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?", url)
    require(match is not None, "origin is not a GitHub repository.")
    return match[1]


def require_immutable_releases(api, repository: str) -> None:
    """Require the repository setting that locks a published release."""
    # WHY: Publishing locks the release only when immutable releases are enabled; the job token cannot check it,
    # because "GET /repos/{owner}/{repo}/immutable-releases" needs the Administration permission, which a
    # GITHUB_TOKEN never has. The documentation names 404 for a disabled setting, but GitHub also answers 200 with
    # "enabled": false (doka-labs/workflows; NestedSet answers "enabled": true).
    # https://docs.github.com/en/rest/repos/repos#check-if-immutable-releases-are-enabled-for-a-repository
    # https://docs.github.com/en/rest/authentication/permissions-required-for-github-apps
    try:
        setting = api.request(f"repos/{repository}/immutable-releases")
    except GitHubError as error:
        if error.code != "github_http_error" or error.http_status != 404:
            raise

        setting = {"enabled": False}

    require(isinstance(setting, dict) and setting.get("enabled") is True,
            f"Immutable releases are not enabled for {repository}, or the token cannot read the setting.")


def git_config(root: Path, key: str) -> str:
    """Return a Git configuration value of the checkout, or an empty string when it is not set."""
    return subprocess.run(["git", "-C", str(root), "config", "--get", key], capture_output=True, text=True,
                          timeout=30, check=False).stdout.strip()


def public_key(signing_key: str) -> str:
    """Return "<type> <base64>" of the SSH key that user.signingkey names."""
    # WHY: user.signingkey holds a key file, "key::" with a literal key, or a literal key starting with "ssh-".
    # https://git-scm.com/docs/git-config#Documentation/git-config.txt-usersigningKey
    if signing_key.startswith("key::"):
        text = signing_key.removeprefix("key::")
    elif signing_key.startswith("ssh-"):
        text = signing_key
    else:
        path = Path(signing_key).expanduser()
        public = path if path.suffix == ".pub" else path.with_name(path.name + ".pub")
        require(public.is_file(), f"The public key of the signing key ({public}) does not exist.")
        text = public.read_text(encoding="utf-8")

    key_type, _, key_data = text.strip().partition(" ")
    require(bool(key_data.split()), "user.signingkey names no SSH public key.")
    return f"{key_type} {key_data.split()[0]}"


def listed(key: str, signers: str) -> bool:
    """Return whether an allowed-signers text lists the key."""
    return any(key in line for line in signers.splitlines() if line.strip() and not line.lstrip().startswith("#"))


PRE_TAG_CHECKS = (
    "Changelog section", "Origin repository", "Immutable releases", "Clean checkout", "Protected line head",
    "Tag unused", "No other tag on the commit", "Version unused on nuget.org", "Pull request qualification",
    "SSH signing format", "Signing key configured", "Signing key allowed", "Signer file for git tag -v",
)


def pre_tag(api, root: Path, version: str, *, fetcher=nuget.fetch, verify=attestation.verify) -> dict:
    """Check on the maintainer's machine, before the candidate starts and without any write, that it can succeed."""
    # WHY: A missing changelog section or a used version would otherwise only show as a failed release run. The
    # product repository's eng/pre-tag-check.sh fetches this code at the commit its release workflow pins, so every
    # line checks with its own version. Every check runs and reports OK or FAIL with a remedy, and a check whose
    # input failed reports what it waits for (MySql eng/release/pre-tag-check.sh). The draft checks run in the
    # release run's Tag check, because the draft exists only there.
    checks: list[dict] = []
    state: dict = {"tag": f"v{version}"}

    def check(subject: str, action, remedy: str, *needs: str) -> None:
        missing = [need for need in needs if need not in state]
        if missing:
            checks.append({"subject": subject, "ok": False, "detail": f"Not checked: needs {', '.join(missing)}."})
            return

        try:
            detail = action()
        except (PublicationError, GitHubError, policies.PolicyError, qualification.QualificationError,
                nuget.NuGetError, OSError, ValueError, KeyError) as error:
            checks.append({"subject": subject, "ok": False, "detail": f"{error} {remedy}".strip()})
            return

        checks.append({"subject": subject, "ok": True, "detail": detail or ""})

    def changelog() -> str:
        release_notes(root, version)
        return f"## [{version}]"

    def origin() -> str:
        state["repository"] = repository_of(root)
        return state["repository"]

    def immutable() -> str:
        require_immutable_releases(api, state["repository"])
        return "enabled"

    def clean() -> str:
        require(not run(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=all"]).strip(),
                "The checkout has uncommitted or untracked files.")
        return ""

    def line_head() -> str:
        branch = run(["git", "-C", str(root), "branch", "--show-current"]).strip()
        require(bool(branch), "The checkout is not on a branch.")
        source_ref = f"refs/heads/{branch}"
        policy = observe_authority(api, state["repository"])["policy"]
        policies.select_line(policy, source_ref, version, purpose="publication")
        commit = run(["git", "-C", str(root), "rev-parse", "HEAD"]).strip()
        require(protected_head(api, state["repository"], source_ref) == commit,
                f"The checkout is not the current head of the protected {branch}.")
        state["policy"], state["commit"], state["source_ref"] = policy, commit, source_ref
        return f"{branch} at {commit}"

    def tag_unused() -> str:
        require(not tag_exists(api, state["repository"], state["tag"]), f"{state['tag']} already exists.")
        return state["tag"]

    def no_other_tag() -> str:
        others = tags_on_commit(root, state["commit"])
        require(not others, f"{state['commit']} already carries the tags {', '.join(others)}.")
        return ""

    def version_unused() -> str:
        names = state["policy"]["release"]["packages"]
        taken = sorted(name for name, found in nuget.unused(names, version, fetcher=fetcher).items()
                       if found != "absent")
        require(not taken, f"{version} is already on nuget.org for {', '.join(taken)}.")
        return ", ".join(names)

    def pr_qualification() -> str:
        # WHY: The release qualification accepts the commit only with the pull request qualification of its tree
        # (MySql's pre-tag check reads the same evidence); the same function decides here.
        tree = qualification.git_tree(root, state["commit"])
        gates = qualification.protected_gates(root, state["repository"], tree, state["source_ref"], state["policy"],
                                              verify=verify)
        return ", ".join(sorted({gate["name"] for gate in gates}))

    def signing_format() -> str:
        # WHY: Tags are SSH-signed; the publish job checks them against .github/allowed_signers.
        require(git_config(root, "gpg.format") == "ssh", "gpg.format is not ssh.")
        return "ssh"

    def signing_key() -> str:
        key = git_config(root, "user.signingkey")
        require(bool(key), "user.signingkey is not set.")
        state["key"] = public_key(key)
        return state["key"].split()[0]

    def signing_allowed() -> str:
        authority = observe_authority(api, state["repository"])
        signers = current_signers(api, state["repository"], authority["commit"])
        require(listed(state["key"], signers), f"The key is not listed in {ALLOWED_SIGNERS} of main.")
        return ALLOWED_SIGNERS

    def signer_file() -> str:
        # WHY: git tag -v verifies an SSH signature against gpg.ssh.allowedSignersFile; without the key there it
        # fails although the tag is valid for the publish job.
        # https://git-scm.com/docs/git-config#Documentation/git-config.txt-gpgsshallowedSignersFile
        configured = git_config(root, "gpg.ssh.allowedSignersFile")
        require(bool(configured), "gpg.ssh.allowedSignersFile is not set.")
        path = Path(configured).expanduser()
        require(path.is_file(), f"{path} does not exist.")
        require(listed(state["key"], path.read_text(encoding="utf-8")), f"The key is not listed in {path}.")
        return str(path)

    check("Changelog section", changelog, f"Add the section ## [{version}] - YYYY-MM-DD to CHANGELOG.md and merge it.")
    check("Origin repository", origin, "Run the command in a checkout whose origin is the GitHub repository.")
    check("Immutable releases", immutable, "Enable immutable releases in the repository or organization settings.",
          "repository")
    check("Clean checkout", clean, "Commit, stash, or remove the changes.")
    check("Protected line head", line_head, "Check out the release line and pull its current head.", "repository")
    check("Tag unused", tag_unused, "Choose the next version.", "repository")
    check("No other tag on the commit", no_other_tag, "Release from a commit that carries no version tag.", "commit")
    check("Version unused on nuget.org", version_unused, "Choose the next version.", "policy")
    check("Pull request qualification", pr_qualification,
          "Merge the change through a pull request whose required checks passed.", "commit")
    check("SSH signing format", signing_format, "Set gpg.format to ssh in the Git configuration.")
    check("Signing key configured", signing_key, "Set user.signingkey to the SSH public key in the Git configuration.")
    check("Signing key allowed", signing_allowed, f"Add the public key to {ALLOWED_SIGNERS} on main.",
          "key", "repository")
    check("Signer file for git tag -v", signer_file,
          "Set gpg.ssh.allowedSignersFile to a file that lists the public key.", "key")
    # WHY: A run that reports fewer checks than it performs has not answered the question, whatever it printed.
    require([item["subject"] for item in checks] == list(PRE_TAG_CHECKS), "The pre-tag check did not complete.")
    return {"tag": state["tag"], "commit": state.get("commit"), "checks": checks,
            "failures": sum(not item["ok"] for item in checks)}
