"""Restrict license exceptions of a dependency review to their exact reviewed NuGet and PyPI versions.

`actions/dependency-review-action` exempts packages listed in
`allow-dependencies-licenses` from the license check at every version: its
`purlsMatch` compares only the package type and name, not the version
(src/purl.ts of v5.0.1). This check reads the action's complete comparison and
fails when an exempt package appears at any version other than the reviewed one.

https://github.com/actions/dependency-review-action/blob/bbc44d14a204704ccc493733616cd1e93a0321ec/src/purl.ts#L92
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

# WHY: The action decodes percent-encoded names. "l%61rk" would exempt every version of lark there without matching
# the version check here, so an entry must spell its name out.
# https://github.com/actions/dependency-review-action/blob/bbc44d14a204704ccc493733616cd1e93a0321ec/src/purl.ts#L63
EXCEPTION_PATTERN = re.compile(r"pkg:(nuget|pypi)/([^@/?#%]+)@([^@/?#]+)")

# WHY: Normalizing a name does not validate it. For example, "-wrong-" is unchanged by normalization but
# cannot identify a Python distribution. NuGet permits underscores at the ends and limits new IDs to 100 characters.
# https://packaging.python.org/en/latest/specifications/name-normalization/
# https://github.com/NuGet/NuGet.Client/blob/b9583fa8e2a75ef624c8a351c0e6057012ef7b03/src/NuGet.Core/NuGet.Packaging/PackageCreation/Utility/PackageIdValidator.cs#L27-L28
PACKAGE_NAMES = {
    "pypi": re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*"),
    "nuget": re.compile(r"(?=.{1,100}\Z)\w+(?:[.-]\w+)*", re.ASCII),
}

# WHY: An exception can outlive the change that introduced it. Reject constraints and wildcards even on
# unrelated PRs. Accept the PyPA version spellings and NuGet's optional fourth component without converting
# them to equivalent versions. Only the exact reviewed text may match the dependency graph.
# https://packaging.python.org/en/latest/specifications/version-specifiers/#appendix-parsing-version-strings-with-regular-expressions
# https://github.com/NuGet/NuGet.Client/blob/b9583fa8e2a75ef624c8a351c0e6057012ef7b03/src/NuGet.Core/NuGet.Versioning/NuGetVersionFactory.cs#L143-L149
# https://learn.microsoft.com/en-us/nuget/concepts/package-versioning#version-basics
EXACT_VERSIONS = {
    "pypi": re.compile(
        r"v?(?:[0-9]+!)?[0-9]+(?:\.[0-9]+)*"
        r"(?:[-_.]?(?:alpha|a|beta|b|preview|pre|c|rc)[-_.]?[0-9]*)?"
        r"(?:-[0-9]+|[-_.]?(?:post|rev|r)[-_.]?[0-9]*)?"
        r"(?:[-_.]?dev[-_.]?[0-9]*)?"
        r"(?:\+[a-z0-9]+(?:[-_.][a-z0-9]+)*)?",
        re.ASCII | re.IGNORECASE,
    ),
    "nuget": re.compile(
        r"(?P<release>[0-9]+(?:\.[0-9]+){0,3})"
        r"(?:-(?P<prerelease>[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*))?"
        r"(?:\+[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*)?"
    ),
}

# WHY: The comparison for Doka.Scim PR 3 reports ecosystem "pip" and package_url "pkg:pypi/lark@1.3.1".
# Compare both fields so inconsistent metadata cannot silently select a different exception.
# https://docs.github.com/en/rest/dependency-graph/dependency-review
# https://api.github.com/repos/doka-labs/Doka.Scim/dependency-graph/compare/4b4e43341605937aaf534d25ea2e74623bfdc9d3...14ef9987baf8cb05d99277151df6d5336fc39510
ECOSYSTEM_TYPES = {"nuget": "nuget", "pip": "pypi"}
TYPE_LABELS = {"nuget": "NuGet", "pypi": "PyPI"}


class LicenseExceptionError(RuntimeError):
    """A license exception is malformed or a dependency change does not match its reviewed version."""


def is_exact_version(kind: str, version: str) -> bool:
    """Validate a version without normalizing the reviewed spelling."""
    match = EXACT_VERSIONS[kind].fullmatch(version)
    if match is None:
        return False

    if kind == "pypi":
        return True

    # WHY: NuGet stores release components as Int32 and forbids leading zeros only in numeric prerelease
    # labels. Compare significant digits as text so even an oversized input needs no integer conversion.
    # https://github.com/NuGet/NuGet.Client/blob/b9583fa8e2a75ef624c8a351c0e6057012ef7b03/src/NuGet.Core/NuGet.Versioning/NuGetVersionFactory.cs#L73-L82
    # https://github.com/NuGet/NuGet.Client/blob/b9583fa8e2a75ef624c8a351c0e6057012ef7b03/src/NuGet.Core/NuGet.Versioning/NuGetVersionFactory.cs#L211
    for component in match["release"].split("."):
        digits = component.lstrip("0")
        if (len(digits), digits) > (10, "2147483647"):
            return False

    labels = (match["prerelease"] or "").split(".")
    return not any(label.isdigit() and len(label) > 1 and label.startswith("0") for label in labels)


def parse_exceptions(text: str) -> dict[tuple[str, str], str]:
    """Parse comma-separated package URLs with exact versions into package type and lower-case name to version."""
    approved = {}
    for entry in text.split(","):
        entry = entry.strip()
        exact = EXCEPTION_PATTERN.fullmatch(entry)
        if exact is None:
            raise LicenseExceptionError(
                f"License exception must be pkg:nuget/Name@version or pkg:pypi/name@version: {entry}")

        kind, name, version = exact.groups()

        # WHY: Python folds runs of punctuation into a hyphen. The action only folds case, so an alias such
        # as typing_extensions would miss the normalized package URL returned for Doka.Scim PR 3.
        # https://peps.python.org/pep-0503/#normalized-names
        # https://github.com/actions/dependency-review-action/blob/bbc44d14a204704ccc493733616cd1e93a0321ec/src/purl.ts#L92
        normalized = re.sub(r"[-_.]+", "-", name).lower()
        if kind == "pypi" and name != normalized:
            raise LicenseExceptionError(
                f"License exception must use the normalized name pkg:pypi/{normalized}: {entry}")

        if not PACKAGE_NAMES[kind].fullmatch(name):
            raise LicenseExceptionError(f"License exception requires a valid {TYPE_LABELS[kind]} package name: {entry}")

        if not is_exact_version(kind, version):
            raise LicenseExceptionError(f"License exception requires an exact version: {entry}")

        # WHY: The entries of two workflow inputs are joined, so a second version must not silently replace the first.
        if approved.setdefault((kind, name.lower()), version) != version:
            raise LicenseExceptionError(f"License exception names more than one version of a package: {entry}")

    return approved


def action_identity(purl: str) -> tuple[str, str] | None:
    """Return the package type and lower-case name the action derives from a NuGet or PyPI package URL, if any."""
    # WHY: Mirrors the action's own purl parsing, including its namespace-only fallback, so a
    # package cannot escape the check through an unusual but accepted package URL.
    # https://github.com/actions/dependency-review-action/blob/bbc44d14a204704ccc493733616cd1e93a0321ec/src/purl.ts#L38-L100
    kind = re.search(r"pkg:([a-zA-Z0-9_-]+)/.*", purl)
    if not purl.startswith("pkg:") or kind is None or kind[1].lower() not in TYPE_LABELS:
        return None

    parts = purl.split("/")
    if len(parts) < 2 or not parts[1]:
        return None

    namespace = unquote(parts[1], errors="strict") if len(parts) > 2 else None
    name = re.search(r"([^@#?]+)[@#?]?.*", "/".join(parts[2:]) if namespace else parts[1])
    name = unquote(name[1], errors="strict") if name else None
    identity = f"{namespace}/{name}" if namespace and name else name or namespace

    return (kind[1].lower(), identity.lower()) if identity else None


def check_changes(changes: object, approved: dict[tuple[str, str], str]) -> None:
    """Fail when an added dependency matches an exception at anything but its exact reviewed metadata."""
    if not isinstance(changes, list):
        raise LicenseExceptionError("Expected the complete dependency comparison array.")

    for change in changes:
        if not isinstance(change, dict) or change.get("change_type") not in ("added", "removed"):
            raise LicenseExceptionError("Invalid dependency comparison entry.")

        if change["change_type"] == "removed":
            continue

        reported = (ECOSYSTEM_TYPES.get((change.get("ecosystem") or "").lower()), (change.get("name") or "").lower())
        raw_purl = change.get("package_url") or ""
        identity = reported if reported in approved else action_identity(raw_purl)
        if identity not in approved:
            continue

        version = approved[identity]
        kind, name = identity
        if (reported != identity or change.get("version") != version
                or unquote(raw_purl, errors="strict").lower() != f"pkg:{kind}/{name}@{version}".lower()):
            raise LicenseExceptionError(
                f"License exception requires consistent {TYPE_LABELS[kind]} {name} {version} metadata. "
                "Review license files before approving another version.")


def fetch_changes(repository: str, base: str, head: str, *, run=subprocess.run) -> list:
    """Read the complete dependency comparison of two commits from the dependency graph API, all pages."""
    # WHY: The comparison is read directly instead of passing the action's output through the shell: a large output
    # failed bash with "Argument list too long" (NestedSet run 44899846960), and expanding it into a run block is a
    # template injection zizmor reports. The API returns the same fields the action uses.
    # https://docs.github.com/en/rest/dependency-graph/dependency-review
    if not all(re.fullmatch(r"[0-9a-f]{40}", value) for value in (base, head)):
        raise LicenseExceptionError("Base and head must be full commit SHAs.")

    route = f"repos/{repository}/dependency-graph/compare/{base}...{head}"
    completed = run(["gh", "api", "--paginate", "--slurp", route], capture_output=True, text=True, timeout=300,
                    check=False)
    if completed.returncode:
        raise LicenseExceptionError("The dependency graph comparison could not be read.")

    try:
        pages = json.loads(completed.stdout)
    except ValueError as error:
        raise LicenseExceptionError("The dependency graph comparison is not valid JSON.") from error

    if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
        raise LicenseExceptionError("Expected the complete dependency comparison array.")

    return [change for page in pages for change in page]


def read_changes(path: Path) -> object:
    """Read the action output, which the workflow stores as one JSON-encoded string."""
    try:
        with path.open(encoding="utf-8") as stream:
            transport = json.load(stream)

        return json.loads(transport) if isinstance(transport, str) else transport
    except (OSError, ValueError) as error:
        raise LicenseExceptionError("Dependency comparison is not readable JSON.") from error


def main(argv: list[str] | None = None) -> int:
    """Run the check from the command line."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--changes", type=Path)
    parser.add_argument("--repository")
    parser.add_argument("--base")
    parser.add_argument("--head")
    parser.add_argument("--exceptions", required=True)
    args = parser.parse_args(argv)

    try:
        approved = parse_exceptions(args.exceptions)
        changes = (read_changes(args.changes) if args.changes is not None
                   else fetch_changes(args.repository or "", args.base or "", args.head or ""))

        check_changes(changes, approved)
    except LicenseExceptionError as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1

    print("License exceptions are restricted to their exact reviewed versions.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
