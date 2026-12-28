"""The data files of the quality dashboard, computed from verified evidence.

Every percentage and every status a page shows is computed here or taken from
the evidence; the browser sorts, filters and draws, and decides nothing.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from tools.coverage import coverage, evidence
from tools.quality_dashboard import comparison, report_pages

# WHY: A tag becomes a file name below data/releases; only the characters of a canonical version are let through,
# so a tag can never name another directory.
TAG = re.compile(r"v[0-9A-Za-z.+-]+\Z")
# WHY: Starting values until the evidence of a product has been measured: a source file above 1 MiB is generated
# or bundled code that nobody reads line by line, and 400 MiB of source text leave more than half of the 1 GB a
# published site may have for the rest of the site.
# https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits
MAX_SOURCE_BYTES = 1024 * 1024
SOURCE_BUDGET_BYTES = 400 * 1024 * 1024


class ProjectionError(RuntimeError):
    """The dashboard data cannot be written from the given releases."""


def write_json(path: Path, value) -> None:
    """Write a data file in a stable form."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # WHY: allow_nan=False keeps NaN and Infinity out, which JSON.parse in a browser rejects.
    # https://docs.python.org/3/library/json.html#json.dumps
    path.write_text(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n",
                    encoding="ascii")


def metric(counter: dict) -> dict:
    """Return a counter with its percentage; a counter without a denominator has none."""
    # WHY: 0/0 is a measurement without anything to cover, which is neither 0% nor 100%; the pages show it as
    # "n/a". The unrounded value is kept so a page never compares or subtracts rounded numbers.
    return {"covered": counter["covered"], "total": counter["total"], "percent": comparison.percent(counter)}


def release_entry(entry: dict) -> dict:
    """Return the catalog row of one release."""
    row = {"tag": entry["tag"], "version": entry["version"], "prerelease": entry["prerelease"],
           "publishedAt": entry["publishedAt"], "evidence": "unavailable", "line": None, "commit": None,
           "lines": None, "branches": None, "assemblies": {}, "tests": None, "regression": None}
    found = entry["evidence"]
    if found is None:
        return row

    totals = comparison.totals(found["coverage"])
    report, regression = found["quality"], found["quality"]["regression"]
    row.update({
        "evidence": "available", "line": report["identity"]["releaseLine"], "commit": report["identity"]["commit"],
        "lines": metric(totals["lines"]), "branches": metric(totals["branches"]),
        "assemblies": {name: {"lines": metric(value["lines"]), "branches": metric(value["branches"])}
                       for name, value in totals["assemblies"].items()},
        "tests": {"passed": sum(item["passed"] for item in report["tests"]),
                  "skipped": sum(item["skipped"] for item in report["tests"]), "projects": len(report["tests"]),
                  "runs": sum(len(item["results"]) for item in report["tests"])},
        "regression": {"baseline": regression["baseline"], "status": regression["status"],
                       "lines": regression["lines"], "branches": regression["branches"]}})
    return row


def release_summary(entry: dict) -> tuple[dict, list[dict]]:
    """Return the summary of a release with evidence and the detail file of each assembly."""
    found = entry["evidence"]
    measured, report = found["coverage"], found["quality"]
    counters = comparison.class_counters(measured)
    critical = {(item["assembly"], item["class"]): item for item in measured["evaluation"]["findings"]
                if item["code"] == "COVERAGE_CLASS_THRESHOLD"}
    generated = evidence.counts_generated(measured)
    assemblies, details = [], []
    for index, assembly in enumerate(measured["assemblies"]):
        finding = next(item for item in measured["evaluation"]["findings"]
                       if item["code"] == "COVERAGE_ASSEMBLY_THRESHOLD" and item["assembly"] == assembly["name"])
        classes = []
        for position, item in enumerate(assembly["classes"]):
            lines, branches = counters[assembly["name"]][item["name"]]
            classes.append({"id": position, "name": item["name"], "lines": metric(lines),
                            "branches": metric(branches),
                            "critical": any(owner == assembly["name"]
                                            and coverage.in_class(item["name"], name, generated=generated)
                                            for owner, name in critical)})

        assemblies.append({"id": index, "name": assembly["name"], "lines": metric(finding["lines"]),
                           "branches": metric(finding["branches"]), "status": finding["status"],
                           "minimumLinePercent": finding["minimumLinePercent"],
                           "minimumBranchPercent": finding["minimumBranchPercent"], "problems": finding["problems"],
                           "classes": classes})
        used = {file["sourceId"] for item in assembly["classes"] for file in item["files"]}
        details.append({
            "schemaVersion": 1, "kind": "doka.dashboard.assembly", "tag": entry["tag"], "assembly": assembly["name"],
            "sources": [source for source in measured["sources"] if source["id"] in used],
            # WHY: A line is four numbers; as an array instead of an object the file of a large assembly is a
            # fraction of the size, and the order is fixed here: number, covered, covered branches, branches.
            "classes": [{"id": position, "name": item["name"], "files": [
                {"sourceId": file["sourceId"],
                 "lines": [[line["number"], int(line["covered"]), line["coveredBranches"], line["totalBranches"]]
                           for line in file["lines"]]} for file in item["files"]]}
                for position, item in enumerate(assembly["classes"])]})

    summary = {
        "schemaVersion": 1, "kind": "doka.dashboard.release", "tag": entry["tag"], "version": entry["version"],
        "prerelease": entry["prerelease"], "publishedAt": entry["publishedAt"],
        "identity": {**measured["identity"], "releaseLine": report["identity"]["releaseLine"],
                     "qualifiedAt": report["identity"]["qualifiedAt"],
                     "qualificationAttempt": report["identity"]["runAttempt"]},
        "status": measured["evaluation"]["status"], "assemblies": assemblies,
        "criticalClasses": [{"assembly": item["assembly"], "class": item["class"], "status": item["status"],
                             "lines": metric(item["lines"]), "branches": metric(item["branches"]),
                             "minimumLinePercent": item["minimumLinePercent"],
                             "minimumBranchPercent": item["minimumBranchPercent"], "problems": item["problems"]}
                            for item in critical.values()],
        "policy": measured["policy"]["snapshot"], "tests": report["tests"], "gates": report["gates"],
        "regression": report["regression"],
        "provenance": {"manifestSha256": found["manifestSha256"], "evidence": found["manifest"]["evidence"],
                       "policySha256": measured["policy"]["sha256"], "aggregation": measured["measurement"]["aggregation"],
                       "reports": measured["measurement"]["reports"]}}
    return summary, details


def source_texts(root: Path, entries: list[dict], *, run=subprocess.run) -> dict[str, list[str]]:
    """Return the text of the measured source files by blob ID, newest release first, within the budget."""
    texts: dict[str, list[str]] = {}
    spent = 0
    for entry in reversed(entries):
        if entry["evidence"] is None:
            continue

        for source in entry["evidence"]["coverage"]["sources"]:
            blob = source["blob"]
            if source["status"] != "resolved" or blob in texts:
                continue

            # WHY: The text is read by blob ID from the Git objects of the checkout, so it is the file of the
            # measured commit, not the file a later commit has under the same path. A blob that the checkout
            # does not hold stays without text; the page then links the line on GitHub.
            completed = run(["git", "-C", str(root), "cat-file", "blob", blob], capture_output=True, timeout=60,
                            check=False)
            data = completed.stdout
            if completed.returncode or len(data) > MAX_SOURCE_BYTES or spent + len(data) > SOURCE_BUDGET_BYTES:
                continue

            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                continue

            spent += len(data)
            texts[blob] = text.splitlines()

    return texts


def write(output: Path, repository: str, entries: list[dict], settings: dict, *, documentation_tag: str,
          root: Path | None = None, run=subprocess.run) -> dict:
    """Write every data file below output and return the catalog."""
    shown = [entry for entry in entries if settings["includePrereleases"] or not entry["prerelease"]
             or entry["tag"] == documentation_tag]
    for entry in shown:
        if not TAG.fullmatch(entry["tag"]):
            raise ProjectionError(f"The tag {entry['tag']} cannot name a data file.")

    catalog = {"schemaVersion": 1, "kind": "doka.dashboard.catalog", "repository": repository,
               "documentationTag": documentation_tag, "sourceText": settings["publishSourceText"],
               "releases": [release_entry(entry) for entry in shown]}
    pages = report_pages.write(output.parent / "reports", shown, settings.get("reports", []), documentation_tag,
                               settings.get("reportLinkHosts", []))
    if pages:
        catalog["reports"] = pages

    write_json(output / "catalog.json", catalog)
    for entry in shown:
        if entry["evidence"] is None:
            continue

        summary, details = release_summary(entry)
        write_json(output / "releases" / f"{entry['tag']}.json", summary)
        for index, detail in enumerate(details):
            write_json(output / "releases" / entry["tag"] / f"{index}.json", detail)

    if settings["publishSourceText"] and root is not None:
        for blob, lines in source_texts(root, shown, run=run).items():
            evidence.require(evidence.SHA1.fullmatch(blob) is not None, "A blob ID is invalid.")
            write_json(output / "sources" / f"{blob}.json",
                       {"schemaVersion": 1, "kind": "doka.dashboard.source", "blob": blob, "lines": lines})

    return catalog
