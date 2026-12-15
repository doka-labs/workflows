"""Command line of the quality dashboard: `python3 -m tools.quality_dashboard <command>`."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from tools.api_reference import site as reference
from tools.coverage.coverage import CoverageError
from tools.quality_dashboard import catalog, config, fixture, projection, site
from tools.release_lines import attestation
from tools.release_lines.github import GitHub, GitHubError
from tools.release_lines.policy import PolicyError
from tools.release_publication import publication
from tools.release_publication.publication import PublicationError

# WHY: A published site may be up to 1 GB; the build stops below that, so a site that has grown too large is
# reported by this check with its size instead of by a failed deployment.
# https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits
MAX_SITE_BYTES = 950 * 1024 * 1024


def _output(name: str, value: str) -> None:
    """Append one step output for GitHub Actions."""
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="ascii") as stream:
            stream.write(f"{name}={value}\n")


def fingerprint(api, repository: str, settings: dict | None) -> str:
    """Bind the site to its settings and, for a dashboard, its release history."""
    # WHY: A second settings read during the build could bind a site containing source text to a later opt-out.
    # Hash the exact settings used by projection.write. Even a site without a dashboard must pass the recheck,
    # but it has no history to fetch. A missing file and an explicit opt-out remain distinguishable.
    # https://docs.github.com/en/rest/repos/contents#get-repository-content
    listed = {}

    if settings and settings["enabled"]:
        for release in catalog.published(api, repository):
            # WHY: GitHub returns at most 100 assets per page. Use the same complete inventory as read_evidence
            # and sort by name so moving an asset between pages does not invalidate an unchanged site.
            # https://docs.github.com/en/rest/releases/assets#list-release-assets
            assets = publication.release_assets(api, repository, release)
            listed[release["tag"]] = {name: [asset.get("digest"), asset.get("size")]
                                      for name, asset in assets.items()}

    inputs = {"settings": settings, "releases": listed}

    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode("utf-8")).hexdigest()


def recorded_configuration(api, repository: str, tag: str, *, verify=attestation.verify,
                           download=publication.asset_bytes) -> str | None:
    """Return the MSBuild configuration a release's packages were packed in, as its qualification records it."""
    release = next((item for item in catalog.published(api, repository) if item["tag"] == tag), None)
    assets = publication.release_assets(api, repository, release) if release else {}
    if publication.CANDIDATE not in assets:
        return None

    data = download(repository, assets[publication.CANDIDATE])

    with tempfile.TemporaryDirectory(prefix="site-owner-") as directory:
        path = Path(directory, publication.CANDIDATE)
        path.write_bytes(data)
        manifest = publication.read_release_document(path)

        # WHY: The qualification of a release is found through the run that attested its candidate manifest, as
        # publication finds it (verify_candidate); a qualification of another run could name another pack.
        origin = attestation.latest(verify(path, repository, attestation.SLSA_PROVENANCE,
                                           source_digest=manifest["commit"], source_ref=manifest["sourceRef"]))

    qualification = publication.run_qualification(manifest, origin["runId"], origin["attempt"], verify=verify)

    # WHY: Qualifications from workflows 0.6.0 on record the configuration of each validated package; earlier
    # ones do not, and then only the caller's input is known.
    recorded = {item.get("configuration") for item in qualification.get("packageValidation", [])
                if isinstance(item, dict)} - {None}
    if len(recorded) > 1:
        raise catalog.CatalogError(f"{tag} packed its packages in several configurations: "
                                   f"{', '.join(sorted(recorded))}.")

    return recorded.pop() if recorded else None


def repository_settings(api, repository: str) -> dict | None:
    """Return the dashboard settings on the default branch, or None for a missing file."""
    # WHY: The file holds presentation only; the evidence of each release is attested with that release. Read from
    # the default branch, the current settings also hold for the site of a release whose commit predates the file,
    # so a repository can enable its dashboard without publishing a release for it. Without "ref" the contents API
    # reads "the repository's default branch".
    # https://docs.github.com/en/rest/repos/contents#get-repository-content
    try:
        response = api.request(f"repos/{repository}/contents/{config.CONFIG_PATH}")
    except GitHubError as error:
        if error.code != "github_http_error" or error.http_status != 404:
            raise

        return None

    if not isinstance(response, dict) or not isinstance(response.get("content"), str):
        raise config.ConfigError("Cannot read quality-dashboard.json from the default branch.")

    return config.parse(base64.b64decode(response["content"]))


def default_branch(api, repository: str) -> str:
    """Return the name of the repository's default branch."""
    response = api.request(f"repos/{repository}")
    name = response.get("default_branch") if isinstance(response, dict) else None
    if not isinstance(name, str) or not name:
        raise catalog.CatalogError("Cannot read the default branch of the repository.")

    return name


def plan(api, repository: str, tag: str, configuration: str, *, verify=attestation.verify,
         download=publication.asset_bytes, deploys: bool = True) -> list[dict]:
    """Return the builds of a release run: the released tag and, for a dashboard, the tag that owns the site."""
    releases = []
    for page in range(1, 101):
        entries = api.request(f"repos/{repository}/releases?per_page=100&page={page}")
        if not isinstance(entries, list):
            raise catalog.CatalogError("The release listing is invalid.")

        releases.extend(entries)
        if len(entries) < 100:
            break

    # WHY: A run that builds a published tag again, started by hand or by the handover of a maintenance line,
    # knows only the tag; its pack-configuration input is the default of the caller. The qualification of the
    # release records the configuration its packages were packed in, and a project can select its package ID or
    # its public API by configuration, so the recorded one is used wherever it exists. The input applies to a
    # release that the listing does not hold yet and to one qualified before 0.6.0.
    # https://learn.microsoft.com/visualstudio/msbuild/msbuild-conditions
    released = recorded_configuration(api, repository, tag, verify=verify, download=download)
    builds = [{"tag": tag, "configuration": released or configuration, "role": "released"}]
    # WHY: A run that does not deploy still builds its own tag, so a broken document fails it. The site of the
    # owner is built by the run on the default branch that this run starts, with the tools that branch pins.
    if not deploys:
        return builds

    # WHY: The owner is named by the rule that decides the deployment (should_deploy). The plan only adds its
    # build; whether a tag is deployed is decided in that tag's own build from the release list at that time.
    owners = [found for found in (reference.released_version(item) for item in releases)
              if found is not None and reference.should_deploy(found, releases)]
    owner = f"v{owners[0]}" if owners else tag
    if owner == tag:
        return builds

    # WHY: The site of another release is built again only for a dashboard, whose history changes with every
    # release; without one the published site already is what that release built.
    settings = repository_settings(api, repository)
    if settings and settings["enabled"]:
        recorded = recorded_configuration(api, repository, owner, verify=verify, download=download)
        builds.append({"tag": owner, "configuration": recorded or configuration, "role": "owner"})

    return builds


def fetch_commits(root: Path, entries: list[dict]) -> None:
    """Fetch the measured commit of every release with evidence, so its source files can be read."""
    for entry in entries:
        if entry["evidence"] is None:
            continue

        commit = entry["evidence"]["coverage"]["identity"]["commit"]
        # WHY: The checkout of the released tag is shallow; the files of an earlier release are read from that
        # release's own commit. A commit that cannot be fetched leaves its files without text, which the page
        # shows as such.
        subprocess.run(["git", "-C", str(root), "fetch", "--no-tags", "--depth=1", "origin", commit],
                       capture_output=True, timeout=300, check=False)


def verify_site(directory: Path) -> str:
    """Check that the built site holds the dashboard's files, that its data is valid JSON, and its size."""
    quality = directory / "quality"
    data = json.loads((quality / "data" / "catalog.json").read_text(encoding="ascii"))
    required = [quality / f"{name}.html" for name, _, _ in site.PAGES]
    required += [quality / "assets" / name for name in ("dashboard.js", "quality.css", "vendor/echarts.min.js",
                                                        "vendor/LICENSE", "vendor/NOTICE")]
    required += [quality / "badges" / name for name in ("line-coverage.svg", "branch-coverage.svg",
                                                        "quality-gate.svg", site.ICON_LICENSE)]
    expected = {quality / "reports" / item["id"] / "index.html": item["sha256"]
                for item in data.get("reports", [])}

    # WHY: DocFX copies wrappers as resources. Verify the copied bytes and
    # reject stray files, especially directly addressable unsandboxed HTML.
    actual = {path for path in (quality / "reports").rglob("*") if path.is_file()}
    if actual != expected.keys() or any(hashlib.sha256(path.read_bytes()).hexdigest() != expected[path]
                                        for path in actual):
        raise projection.ProjectionError("The built report pages differ from the selected wrappers.")

    if expected:
        required.append(quality / "reports.html")

    for release in data["releases"]:
        if release["evidence"] == "available":
            summary = quality / "data" / "releases" / f"{release['tag']}.json"
            required.append(summary)
            if summary.is_file():
                required += [quality / "data" / "releases" / release["tag"] / f"{item['id']}.json"
                             for item in json.loads(summary.read_text(encoding="ascii"))["assemblies"]]

    missing = sorted(str(path.relative_to(directory)) for path in required if not path.is_file())
    if missing:
        raise projection.ProjectionError(f"The built site lacks: {', '.join(missing)}.")

    for path in (quality / "data").rglob("*.json"):
        json.loads(path.read_text(encoding="ascii"))

    lock = json.loads((quality / "assets" / "vendor" / "echarts.lock.json").read_text(encoding="utf-8"))
    for name, expected in lock["files"].items():
        # WHY: The chart library is the one file of the site that is not written here; its digest is compared
        # with the reviewed one, so a changed copy is never published.
        if hashlib.sha256((quality / "assets" / "vendor" / name).read_bytes()).hexdigest() != expected["sha256"]:
            raise projection.ProjectionError(f"{name} differs from the reviewed ECharts {lock['version']} file.")

    # WHY: The badges contain icons under the MIT license, which requires its notice with every copy.
    if (quality / "badges" / site.ICON_LICENSE).read_bytes() != (site.ICONS / "LICENSE").read_bytes():
        raise projection.ProjectionError(f"{site.ICON_LICENSE} differs from the license of the vendored icons.")

    size = sum(path.stat().st_size for path in directory.rglob("*") if path.is_file())
    if size > MAX_SITE_BYTES:
        raise projection.ProjectionError(f"The site has {size} bytes, more than the {MAX_SITE_BYTES} a build may "
                                         "publish.")

    return f"{len(data['releases'])} releases, {size} bytes"


def main(argv: list[str] | None = None) -> int:
    """Run one command and return its exit code."""
    parser = argparse.ArgumentParser(prog="python3 -m tools.quality_dashboard")
    commands = parser.add_subparsers(dest="command", required=True)

    build = commands.add_parser("build", help="Write the dashboard of a repository into its DocFX stage.")
    build.add_argument("--repository", required=True)
    build.add_argument("--root", type=Path, required=True, help="Checkout of the released tag.")
    build.add_argument("--stage", type=Path, required=True, help="The .docfx directory of the checkout.")
    build.add_argument("--tag", required=True, help="Released tag the site documents.")

    preview = commands.add_parser("preview", help="Write a dashboard of synthetic releases into a DocFX stage.")
    preview.add_argument("--stage", type=Path, required=True)

    planned = commands.add_parser("plan", help="Name the tags a release run builds.")
    planned.add_argument("--repository", required=True)
    planned.add_argument("--tag", required=True, help="Released tag v<version>.")
    planned.add_argument("--pack-configuration", required=True,
                         help="MSBuild configuration in which the released tag's packages were packed.")
    planned.add_argument("--ref", help="Git ref of the run, refs/heads/<branch>. A run on another branch than the "
                                       "default branch builds its tag and hands the deployment over.")

    print_fingerprint = commands.add_parser("fingerprint", help="Print the digest of the dashboard inputs.")
    print_fingerprint.add_argument("--repository", required=True)
    print_fingerprint.add_argument("--expect", help="Fail unless the digest equals this one.")

    verify = commands.add_parser("verify-site", help="Check the dashboard files of a built site.")
    verify.add_argument("--site", type=Path, required=True)
    args = parser.parse_args(argv)

    try:
        if args.command == "build":
            api = GitHub()
            settings = repository_settings(api, args.repository)
            _output("fingerprint", fingerprint(api, args.repository, settings))

            if not settings or not settings["enabled"]:
                _output("enabled", "false")
                print("The repository enables no quality dashboard; the site is built without one.")

                return 0

            entries = catalog.build(api, args.repository, documentation_tag=args.tag)
            if settings["publishSourceText"]:
                fetch_commits(args.root.resolve(), entries)

            stage = args.stage.resolve()
            written = projection.write(stage / "quality" / "data", args.repository, entries, settings,
                                       documentation_tag=args.tag, root=args.root.resolve())
            site.write(stage, written)

            _output("enabled", "true")
            print(f"Dashboard for {len(written['releases'])} releases.")

            return 0

        if args.command == "plan":
            api = GitHub()
            # WHY: The github-pages environment admits the default branch only, so a run on a maintenance branch
            # cannot deploy. It hands over to a run on the default branch instead of failing after the release.
            branch = default_branch(api, args.repository)
            deploys = args.ref is None or args.ref == f"refs/heads/{branch}"
            builds = plan(api, args.repository, args.tag, args.pack_configuration, deploys=deploys)
            _output("builds", json.dumps(builds))
            _output("handoff", "false" if deploys else "true")
            _output("default-branch", branch)
            print("Build " + ", ".join(f"{item['tag']} ({item['configuration']})" for item in builds) + ".")
            if not deploys:
                print(f"{args.ref} does not deploy the site; the run on {branch} does.")

            return 0

        if args.command == "preview":
            stage = args.stage.resolve()
            # WHY: The preview shows the pages with invented numbers; its repository name says so on every page
            # that names it, and no command publishes this stage.
            written = projection.write(stage / "quality" / "data", fixture.REPOSITORY, fixture.releases(),
                                       {"includePrereleases": True, "publishSourceText": False},
                                       documentation_tag="v1.1.0")
            site.write(stage, written)
            print("Preview dashboard of synthetic releases written; it is no evidence of any release.")
            return 0

        if args.command == "fingerprint":
            api = GitHub()
            settings = repository_settings(api, args.repository)
            value = fingerprint(api, args.repository, settings)

            if args.expect is not None and value != args.expect:
                print("::error::The site fingerprint is missing or the dashboard settings or releases changed. "
                      "Run the workflow again to rebuild the site.", file=sys.stderr)

                return 1

            print(value)

            return 0

        print(f"Dashboard files are complete: {verify_site(args.site.resolve())}.")
        return 0
    except (catalog.CatalogError, config.ConfigError, projection.ProjectionError, CoverageError, PublicationError,
            GitHubError, PolicyError, OSError, ValueError, KeyError) as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
