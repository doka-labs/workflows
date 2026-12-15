"""Synthetic releases for a local preview and for tests of the pages; never evidence of a real release."""

from __future__ import annotations

from tools.coverage import evidence
from tools.coverage.coverage import Line, counts

REPOSITORY = "doka-labs/Fixture"


def _coverage(version: str, commit: str, shape: dict[str, dict[str, list[tuple[int, bool, int, int]]]]) -> dict:
    """Return a coverage document for assemblies given as class name to lines."""
    sources, assemblies, findings = [], [], []
    for assembly, classes in sorted(shape.items()):
        measured, entries = [], []
        for name, lines in sorted(classes.items()):
            identity = f"s{len(sources) + 1}"
            path = "src/" + assembly + "/" + name.rsplit(".", 1)[-1] + ".cs"
            sources.append({"id": identity, "status": "resolved", "path": path, "blob": f"{len(sources) + 1:040x}"})
            entries.append({"name": name, "files": [{"sourceId": identity, "lines": [
                {"number": number, "covered": covered, "coveredBranches": hit, "totalBranches": total}
                for number, covered, hit, total in lines]}]})
            measured += [Line(covered, hit, total) for _, covered, hit, total in lines]

        covered, branched = counts(measured)
        assemblies.append({"name": assembly, "classes": entries})
        findings.append({"code": "COVERAGE_ASSEMBLY_THRESHOLD", "assembly": assembly, "class": None,
                         "status": "passed", "lines": covered, "branches": branched, "minimumLinePercent": 1,
                         "minimumBranchPercent": 1 if branched["total"] else None, "problems": []})

    policy = {"schemaVersion": 1, "evidenceMaxAgeSeconds": None, "criticalClasses": [], "patch": None,
              "regression": None,
              "assemblies": [{"name": item["assembly"], "minimumLinePercent": item["minimumLinePercent"],
                              "minimumBranchPercent": item["minimumBranchPercent"]} for item in findings]}
    document = {
        "schemaVersion": 1, "kind": evidence.KIND,
        "identity": {"repository": REPOSITORY, "repositoryId": "1", "commit": commit, "tree": "e" * 40,
                     "workflowRepository": "doka-labs/workflows", "workflowCommit": "f" * 40, "runId": "1",
                     "runAttempt": 1, "context": "release-candidate", "releaseVersion": version,
                     "measuredAt": "2026-12-01T00:00:00Z"},
        "measurement": {"aggregation": evidence.AGGREGATION, "scope": "policy-assemblies",
                        "criticalClasses": evidence.CRITICAL_CLASSES,
                        "reports": [{"file": "unit.cobertura.xml", "sha256": "a" * 64}]},
        "policy": {"sha256": "b" * 64, "snapshot": policy, "shippedAssemblies": sorted(shape)},
        "sources": sources, "assemblies": assemblies,
        "evaluation": {"status": "passed", "findings": findings}, "patch": None}
    evidence.check(document)
    return document


def entry(version: str, shape: dict | None, *, line: str = "refs/heads/main", regression: dict | None = None,
          commit: str = "c" * 40) -> dict:
    """Return a catalog entry of one synthetic release; without a shape it has no evidence."""
    from tools.quality_dashboard import quality
    from tools.release_lines import policy as policies

    release = {"id": 1, "tag": f"v{version}", "version": version,
               "prerelease": policies.parse_version(version).is_prerelease, "publishedAt": "2026-12-01T00:00:00Z",
               "evidence": None}
    if shape is None:
        return release

    measured = _coverage(version, commit, shape)
    report = quality.build(
        measured, "d" * 64, release_line=line, qualification_only=False, run_attempt=1,
        tests=[{"assembly": "Fixture.Tests", "project": "tests/Fixture.Tests/Fixture.Tests.csproj", "passed": 40,
                "skipped": 2, "trx": [{"file": "unit.trx", "sha256": "1" * 64}]}],
        gates=[{"name": "required / Required", "kind": "protected-check"}], qualified_at="2026-12-01T00:10:00Z",
        regression=regression or {"baseline": None, "status": "unavailable", "lines": None, "branches": None,
                                  "assemblies": [], "problems": [],
                                  "reason": "No earlier release of the line has coverage evidence."})
    release["evidence"] = {"manifest": {"evidence": {quality.COVERAGE_ASSET: "d" * 64, quality.QUALITY_ASSET: "9" * 64}},
                           "manifestSha256": "7" * 64, "coverage": measured, "quality": report}
    return release


def releases() -> list[dict]:
    """Return a small history: a release without evidence, a pre-release and two stable releases."""
    def lines(count: int, covered: int, branches: int = 0) -> list[tuple[int, bool, int, int]]:
        return [(number, number <= covered, min(branches, 1) if number <= covered else 0, min(branches, 2))
                for number in range(1, count + 1)]

    first = {"Fixture.Core": {"Fixture.Core.Parser": lines(40, 30, 2), "Fixture.Core.Writer": lines(20, 20)},
             "Fixture.Data": {"Fixture.Data.Store": lines(60, 33, 2)}}
    second = {"Fixture.Core": {"Fixture.Core.Parser": lines(44, 40, 2), "Fixture.Core.Writer": lines(20, 20)},
              "Fixture.Data": {"Fixture.Data.Store": lines(60, 45, 2), "Fixture.Data.Cache": lines(12, 3)}}
    return [entry("0.9.0", None), entry("1.0.0-rc.1", first), entry("1.0.0", first),
            entry("1.1.0", second, regression={"baseline": "v1.0.0", "status": "comparable", "lines": 6.9,
                                               "branches": 4.2, "assemblies": [], "problems": [], "reason": None})]
