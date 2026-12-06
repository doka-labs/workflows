"""The artifacts of a workflow run, listed and downloaded through the REST API.

actions/download-artifact extracts one matching artifact directly into the
target directory and several into one directory each, and an archive may hold
directories of its own, so the directory of a file does not name its artifact.
Here every artifact is extracted into a directory with its own name.
"""

from __future__ import annotations

import fnmatch
import io
import subprocess
import zipfile
from pathlib import Path, PurePosixPath

from tools.release_lines.github import GitHubError

# WHY: A bound on the pages of the artifact list; a run with more artifacts is refused instead of read in part.
MAX_PAGES = 10


def content(repository: str, artifact: dict) -> bytes:
    """Download one artifact as its ZIP archive."""
    # WHY: The endpoint redirects to a short-lived URL, which gh follows; the token needs actions: read.
    # https://docs.github.com/en/rest/actions/artifacts#download-an-artifact
    data = subprocess.run(["gh", "api", f"repos/{repository}/actions/artifacts/{artifact['id']}/zip"],
                          capture_output=True, timeout=600, check=False)
    if data.returncode != 0:
        raise GitHubError(f"Cannot download the artifact {artifact.get('name')}.")

    return data.stdout


def listed(api, repository: str, run_id: int) -> list[dict]:
    """Return the artifacts of a run that still exist."""
    found = []
    for page in range(1, MAX_PAGES + 1):
        response = api.request(f"repos/{repository}/actions/runs/{run_id}/artifacts?per_page=100&page={page}")
        entries = response.get("artifacts") if isinstance(response, dict) else None
        if not isinstance(entries, list):
            raise GitHubError("The artifact list of the run has no artifacts field.")

        found += [entry for entry in entries if not entry.get("expired")]
        if len(entries) < 100:
            return found

    raise GitHubError(f"The run has more than {MAX_PAGES * 100} artifacts.")


def newest(entries: list[dict]) -> list[dict]:
    """Return one artifact per name, the one with the greatest ID."""
    # WHY: A job that runs again uploads an artifact with the name of the earlier attempt, and the run lists
    # both. actions/download-artifact asks for the latest ones, which the toolkit selects by the greatest ID per
    # name (filterLatest); the same selection keeps a re-run from failing or mixing two attempts.
    # https://github.com/actions/toolkit/blob/main/packages/artifact/src/internal/find/list-artifacts.ts
    chosen: dict[str, dict] = {}
    for entry in entries:
        if entry["name"] not in chosen or entry["id"] > chosen[entry["name"]]["id"]:
            chosen[entry["name"]] = entry

    return [entry for entry in entries if chosen[entry["name"]] is entry]


def download(api, repository: str, run_id: int, pattern: str, output: Path, *, fetch=content) -> list[str]:
    """Extract the newest artifact of each name that matches the pattern into a directory with that name."""
    names = []
    for artifact in newest(listed(api, repository, run_id)):
        name = artifact["name"]
        if not fnmatch.fnmatchcase(name, pattern):
            continue

        # WHY: The name becomes a directory and every member a path below it; neither may leave that directory.
        if name in ("", ".", "..") or "/" in name or "\\" in name:
            raise GitHubError(f"The artifact name {name!r} cannot be a directory.")

        target = output / name
        with zipfile.ZipFile(io.BytesIO(fetch(repository, artifact))) as archive:
            for member in archive.infolist():
                path = PurePosixPath(member.filename)
                if path.is_absolute() or ".." in path.parts or "\\" in member.filename:
                    raise GitHubError(f"The artifact {name} holds the unsafe path {member.filename!r}.")

                if member.is_dir():
                    continue

                destination = target.joinpath(*path.parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(archive.read(member))

        names.append(name)

    return names
