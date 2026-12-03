"""Patch coverage: the coverage of the lines a pull request adds.

The lines come from the difference between the pull request's base commit and
the tested commit; their coverage comes from the merged measurement of the
gate, so a line counts here exactly as it counts in the assembly thresholds.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from tools.coverage.coverage import CoverageError, Line, counts

SHA = re.compile(r"[0-9a-f]{40}\Z")
# WHY: A hunk header of the unified format is "@@ -<old start>[,<old count>] +<new start>[,<new count>] @@"; a
# count that is left out is 1. https://www.gnu.org/software/diffutils/manual/html_node/Detailed-Unified.html
HUNK = re.compile(rb"^@@ -[0-9]+(?:,[0-9]+)? \+([0-9]+)(?:,([0-9]+))? @@", re.MULTILINE)


def _git(root: Path, *arguments: str, run=subprocess.run) -> bytes:
    """Run git in the checkout without external diff or text conversion programs and return its output."""
    # WHY: Without it git reads a path after "--" as a pattern, so "A[b].cs" also matched "Ab.cs" and gave that
    # file's lines to the wrong file; --literal-pathspecs makes git "treat pathspecs literally (i.e. no globbing,
    # no pathspec magic)". https://git-scm.com/docs/git#Documentation/git.txt---literal-pathspecs
    completed = run(["git", "--literal-pathspecs", "-C", str(root), *arguments], capture_output=True, timeout=300,
                    check=False)
    if completed.returncode:
        raise CoverageError(f"git {arguments[0]} failed while reading the change of the pull request.")

    return completed.stdout


def added_lines(root: Path, base: str, head: str = "HEAD", *, run=subprocess.run) -> dict[str, set[int]]:
    """Return the line numbers each changed file has in head and not in base, by its path in head."""
    if not SHA.fullmatch(base):
        raise CoverageError("The base of the pull request must be a full commit ID.")

    # WHY: With --name-status, -z makes git "not munge pathnames and use NULs as output field terminators", so a
    # path with spaces, quotes or non-ASCII characters is read exactly; a rename or copy has its score in the
    # status and two paths. With rename detection a file that only moved has no added lines.
    # https://git-scm.com/docs/git-diff#Documentation/git-diff.txt--z
    fields = _git(root, "diff", "--name-status", "-z", "--find-renames", "--no-ext-diff", base, head,
                  run=run).split(b"\0")
    changed: list[tuple[bytes | None, bytes]] = []
    index = 0
    while index < len(fields) and fields[index]:
        status = fields[index][:1]
        if status in (b"R", b"C"):
            changed.append((fields[index + 1], fields[index + 2]))
            index += 3
            continue

        # WHY: A deleted file has no line in head. A type change (T) is a "change in the type of the file (regular
        # file, symbolic link or submodule)"; a link that became a regular file has new source lines, which its
        # patch shows as an added file, so it is read like a modified one.
        # https://git-scm.com/docs/git-diff#Documentation/git-diff.txt---diff-filterACDMRTUXB
        if status in (b"A", b"M", b"T"):
            changed.append((None, fields[index + 1]))

        index += 2

    result: dict[str, set[int]] = {}
    for old, new in changed:
        try:
            path = new.decode("utf-8")
        except UnicodeDecodeError:
            continue

        # WHY: --unified=0 leaves only changed lines in a hunk, so the new range of each hunk header is exactly
        # the added lines; --no-textconv and --no-ext-diff keep a configured program from rewriting the content.
        # A binary file has no hunk. https://git-scm.com/docs/git-diff#Documentation/git-diff.txt---unifiedltngt
        paths = [new] if old is None else [old, new]
        patch = _git(root, "diff", "--unified=0", "--find-renames", "--no-ext-diff", "--no-textconv", "--no-color",
                     base, head, "--", *(item.decode("utf-8", "surrogateescape") for item in paths), run=run)
        numbers = set()
        for match in HUNK.finditer(patch):
            start, count = int(match[1]), int(match[2]) if match[2] is not None else 1
            numbers.update(range(start, start + count))

        if numbers:
            result[path] = numbers

    return result


def measure(merged: dict[str, dict[tuple[str, str, int], Line]], policy: dict, added: dict[str, set[int]],
            tracked: dict[str, str], base: str) -> dict:
    """Return the patch coverage of the added lines over the policy's assemblies, with the threshold result."""
    names = [entry["name"] for entry in policy["assemblies"]]
    by_file: dict[str, list[Line]] = {}
    unresolved = False
    for name in names:
        for (source, _, number), line in merged.get(name, {}).items():
            if source not in tracked:
                unresolved = True
            elif number in added.get(source, ()):
                by_file.setdefault(source, []).append(line)

    measured, branched = counts([line for lines in by_file.values() for line in lines])
    # WHY: A measured source that is no file of the commit can be a changed file under another name, so its added
    # lines may be missing here; such a value is reported and never enforced. Without an instrumented added line
    # there is nothing to measure, which is not full coverage.
    status = "partial" if unresolved else "measured" if measured["total"] else "not-applicable"
    floors = policy["patch"]
    problems = []
    if floors is not None and status == "measured":
        line_percent = 100 * measured["covered"] / measured["total"]
        if line_percent < floors["minimumLinePercent"]:
            problems.append(f"Patch line coverage {line_percent:.2f}% is below "
                            f"{floors['minimumLinePercent']:.2f}%.")

        # WHY: Added lines without branches do not miss a branch floor; the assembly thresholds already say
        # whether a surface may have branches at all.
        if branched["total"]:
            branch_percent = 100 * branched["covered"] / branched["total"]
            if branch_percent < floors["minimumBranchPercent"]:
                problems.append(f"Patch branch coverage {branch_percent:.2f}% is below "
                                f"{floors['minimumBranchPercent']:.2f}%.")

    files = []
    for path in sorted(by_file):
        lines, branches = counts(by_file[path])
        files.append({"path": path, "lines": lines, "branches": branches})

    return {"base": base, "status": status, "lines": measured, "branches": branched, "files": files,
            "minimumLinePercent": floors["minimumLinePercent"] if floors else None,
            "minimumBranchPercent": floors["minimumBranchPercent"] if floors else None, "problems": problems}


def summary(result: dict) -> str:
    """Return the summary line of a patch measurement."""
    lines, branches = result["lines"], result["branches"]
    if result["status"] == "not-applicable":
        return "patch: no instrumented line was added"

    def percent(counter: dict) -> str:
        return f"{100 * counter['covered'] / counter['total']:.2f}%" if counter["total"] else "n/a"

    note = " (partial: a measured source is no file of the commit)" if result["status"] == "partial" else ""
    return (f"patch: lines {lines['covered']}/{lines['total']} ({percent(lines)}), branches "
            f"{branches['covered']}/{branches['total']} ({percent(branches)}){note}")
