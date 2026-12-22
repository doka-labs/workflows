"""The releases of a repository with their verified evidence.

Release assets are the only source: an evidence file counts when the release's
attested candidate manifest names it by digest and its bytes have that digest.
A release without evidence is a gap, never an error.
"""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from tools.coverage import coverage, evidence
from tools.quality_dashboard import quality, reports, runs
from tools.release_lines import artifacts, attestation
from tools.release_lines import policy as policies
from tools.release_lines.github import GitHubError
from tools.release_publication import publication


class CatalogError(RuntimeError):
    """The releases cannot be read, or a release names evidence that cannot be verified."""


def published(api, repository: str) -> list[dict]:
    """Return every published release tagged v<version>, lowest version first."""
    releases = []
    # WHY: The list endpoint returns at most 100 releases per page, so every page is read; a listing that ends
    # early would show a history with silent gaps. https://docs.github.com/en/rest/releases/releases#list-releases
    for page in range(1, 101):
        entries = api.request(f"repos/{repository}/releases?per_page=100&page={page}")
        if not isinstance(entries, list):
            raise CatalogError("The release listing is invalid.")

        releases.extend(entries)
        if len(entries) < 100:
            break
    else:
        raise CatalogError("The release listing has more than 10000 entries.")

    found = {}
    for release in releases:
        tag = release.get("tag_name")
        # WHY: A draft has no public assets and can still change; only a published release is history.
        if release.get("draft") is not False or not isinstance(tag, str) or not tag.startswith("v"):
            continue

        try:
            version = policies.parse_version(tag[1:])
        except policies.PolicyError:
            continue

        if tag in found:
            raise CatalogError(f"Two releases carry the tag {tag}.")

        found[tag] = {"id": release.get("id"), "tag": tag, "version": tag[1:],
                      "prerelease": version.is_prerelease, "publishedAt": release.get("published_at")}

    def key(item: dict):
        return _Order(item["version"])

    return sorted(found.values(), key=key)


class _Order:
    """Sort key that orders versions by SemVer precedence."""

    def __init__(self, version: str):
        self.version = version

    def __lt__(self, other: _Order) -> bool:
        return policies.compare_versions(self.version, other.version) < 0


def read_evidence(api, repository: str, release: dict, *, verify=attestation.verify,
                  download=publication.asset_bytes, artifact=artifacts.content, keep_reports: bool = False,
                  baseline_only: bool = False) -> dict | None:
    """Return the verified evidence documents of a release, or None when it published none."""
    assets = publication.release_assets(api, repository, release)
    if publication.CANDIDATE not in assets:
        return None

    data = download(repository, assets[publication.CANDIDATE])
    try:
        manifest = coverage.decode(data, publication.CANDIDATE, limit=publication.MAX_MANIFEST_BYTES)
    except coverage.CoverageError as error:
        raise CatalogError(f"{release['tag']}: candidate.json is not valid JSON.") from error

    # WHY: Releases from before the evidence existed, and releases of a repository without a dashboard, have a
    # manifest without the field. They stay a gap in the history; nothing is added to an immutable release.
    if isinstance(manifest, dict) and "reports" in manifest and not manifest.get("evidence"):
        raise CatalogError("The release declares reports without dashboard evidence.")

    if not isinstance(manifest, dict) or not manifest.get("evidence"):
        return None

    try:
        with tempfile.TemporaryDirectory(prefix="release-evidence-") as directory:
            root = Path(directory)
            path = root / publication.CANDIDATE
            path.write_bytes(data)
            publication.require_schema_version(manifest, path)

            if (manifest.get("repository"), manifest.get("tag")) != (repository, release["tag"]):
                raise CatalogError("candidate.json belongs to another release.")

            # WHY: The manifest names the evidence by digest, and the release-candidate workflow attested the
            # manifest after checking those digests against the attested qualification. Verifying that
            # provenance for the manifest's own commit and line therefore binds the evidence to the
            # qualification; a digest reported by the release API alone would not.
            origins = verify(path, repository, attestation.SLSA_PROVENANCE,
                             source_digest=manifest["commit"], source_ref=manifest["sourceRef"])

            # WHY: The coverage baseline needs only the two evidence files.
            # An unrelated HTML download must never gate a later qualification.
            # Pages checks the full delivery, including reports hidden by settings.
            checked = dict(manifest)
            if baseline_only:
                checked.pop("reports", None)

            report_files = publication.bound_reports(checked)
            if report_files and not origins:
                raise CatalogError("Missing candidate provenance for reports.")

            for name, digest in publication.expected_assets(checked).items():
                if name not in quality.ASSETS and name not in report_files:
                    continue

                if name not in assets:
                    raise CatalogError(f"The asset {name} is missing.")

                if name in report_files and not 0 < assets[name].get("size", 0) <= reports.MAX_BYTES:
                    raise CatalogError(f"Invalid report size for {name}.")

                content = download(repository, assets[name])
                if hashlib.sha256(content).hexdigest() != digest:
                    raise CatalogError(f"The asset {name} differs from the candidate manifest.")

                (root / name).write_bytes(content)

            # WHY: Compare both directions. An older candidate workflow could
            # omit reports that a newer qualification declared for this run.
            qualified = {}
            if not baseline_only and origins:
                origin = attestation.latest(origins)
                qualified = publication.run_qualification(manifest, origin["runId"], origin["attempt"], verify=verify)

            binding = qualified if report_files or "reports" in qualified else {"evidence": manifest["evidence"]}
            publication.require_evidence(checked, binding, root)

            documents = {name: (root / name).read_bytes() for name in report_files} if keep_reports else {}

            # WHY: The evidence holds one sum per test project. The runs come from the attested qualification of
            # the candidate's own run, which records them since 0.9.0, and otherwise from the result files of
            # that run while they exist; the sum is shown when neither has them.
            report, kept = quality.parse((root / quality.QUALITY_ASSET).read_bytes()), None
            if artifact is not None:
                recorded = runs.attested(report, qualified) if qualified else None

                report, kept = (recorded, None) if recorded is not None else runs.recover(
                    api, repository, report, download=artifact)

            if kept is not None:
                print(f"::notice::{release['tag']}: the test counts are the sum over the runs: {kept.rstrip('.')}.")

            return {"manifest": manifest, "manifestSha256": hashlib.sha256(data).hexdigest(),
                    "coverage": evidence.parse((root / quality.COVERAGE_ASSET).read_bytes()),
                    "quality": report, "reports": documents}
    except (CatalogError, publication.PublicationError, GitHubError, coverage.CoverageError, KeyError) as error:
        # WHY: A release that names evidence must have it. An unverifiable file is reported and stops the build,
        # so the published site is kept instead of showing the release as if it had never measured anything.
        raise CatalogError(f"{release['tag']}: the evidence cannot be verified: {error}") from error


def baseline(entries: list[dict], version: str, line: str) -> dict | None:
    """Return the nearest lower release of the same line that has evidence."""
    # WHY: The predecessor on the line is what the candidate replaces for its users, whatever its channel: a
    # stable release is compared with its last release candidate, and the next pre-release with that stable one.
    lower = [entry for entry in entries
             if entry.get("evidence") is not None and entry["evidence"]["quality"]["identity"]["releaseLine"] == line
             and policies.compare_versions(entry["version"], version) < 0]
    return lower[-1] if lower else None


def find_baseline(api, repository: str, version: str, line: str, *, verify=attestation.verify,
                  download=publication.asset_bytes) -> dict | None:
    """Return the nearest lower release of the line with evidence, reading as few releases as needed."""
    lower = [release for release in published(api, repository)
             if policies.compare_versions(release["version"], version) < 0]
    for release in reversed(lower):
        # WHY: A baseline is compared by its coverage alone, so the result files of its run are not read.
        found = read_evidence(api, repository, release, verify=verify, download=download, artifact=None,
                              baseline_only=True)
        if found is not None and found["quality"]["identity"]["releaseLine"] == line:
            return {**release, "evidence": found}

    return None


def build(api, repository: str, *, verify=attestation.verify, download=publication.asset_bytes,
          artifact=artifacts.content, documentation_tag: str | None = None) -> list[dict]:
    """Return every published release, lowest version first, each with its verified evidence or None."""
    entries = []
    for release in published(api, repository):
        entries.append({**release, "evidence": read_evidence(api, repository, release, verify=verify,
                                                             download=download, artifact=artifact,
                                                             keep_reports=release["tag"] == documentation_tag)})

    return entries
