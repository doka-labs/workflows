"""Comparison of two coverage measurements: totals, per-assembly deltas and the regression threshold."""

from __future__ import annotations

import fractions

from tools.coverage import evidence
from tools.coverage.coverage import Line, counts


def totals(document: dict) -> dict:
    """Return the line and branch counters of a coverage evidence document, in total and per assembly."""
    findings = [item for item in document["evaluation"]["findings"] if item["code"] == "COVERAGE_ASSEMBLY_THRESHOLD"]
    result = {"assemblies": {item["assembly"]: {"lines": item["lines"], "branches": item["branches"]}
                             for item in findings}}
    # WHY: The project value is the sum of the counters of the policy's assemblies over the sum of their
    # denominators, so a large assembly weighs as much as its lines; a mean of percentages would let a small
    # assembly move the value as far as a large one. Critical classes are parts of assemblies and are not added.
    for name in ("lines", "branches"):
        result[name] = {"covered": sum(item[name]["covered"] for item in findings),
                        "total": sum(item[name]["total"] for item in findings)}

    return result


def percent(counter: dict) -> float | None:
    """Return the percentage of a counter, or None without a denominator."""
    return 100 * counter["covered"] / counter["total"] if counter["total"] else None


def _delta(base: dict, head: dict) -> float | None:
    """Return head minus base in percentage points, or None when either has no denominator."""
    first, second = percent(base), percent(head)
    return None if first is None or second is None else second - first


def dropped_beyond(base: dict, head: dict, limit: float) -> bool:
    """Return whether head's percentage is more than limit percentage points below base's, computed exactly."""
    # WHY: 902/1000 to 901/1000 is a drop of exactly 0.10 percentage points, but the float difference is
    # 0.10000000000000853 and would exceed a limit of 0.10. The counters are whole numbers and str() of a float is
    # its shortest decimal form, the number written in the policy, so fractions compare exactly.
    # https://docs.python.org/3/tutorial/floatingpoint.html
    if not base["total"] or not head["total"]:
        return False

    drop = (fractions.Fraction(100 * base["covered"], base["total"])
            - fractions.Fraction(100 * head["covered"], head["total"]))
    return drop > fractions.Fraction(str(limit))


def compare(base: dict | None, head: dict, floors: dict | None = None) -> dict:
    """Compare a measurement with its baseline and apply the regression threshold when both are comparable."""
    measured = totals(head)
    if base is None:
        return {"status": "unavailable", "lines": None, "branches": None, "assemblies": [], "problems": [],
                "reason": "No earlier release of the line has coverage evidence."}

    earlier = totals(base)
    # WHY: A total over other assemblies is another quantity: a new assembly with low coverage lowers it without
    # any code getting worse. The two totals are compared and enforced only for the same assemblies and the same
    # merge rule; otherwise the common assemblies are shown and nothing is enforced.
    comparable = (set(earlier["assemblies"]) == set(measured["assemblies"])
                  and base["measurement"]["aggregation"] == head["measurement"]["aggregation"]
                  == evidence.AGGREGATION)
    assemblies = [{"name": name,
                   "lines": _delta(earlier["assemblies"][name]["lines"], measured["assemblies"][name]["lines"]),
                   "branches": _delta(earlier["assemblies"][name]["branches"],
                                      measured["assemblies"][name]["branches"])}
                  for name in sorted(set(earlier["assemblies"]) & set(measured["assemblies"]))]
    result = {"status": "comparable" if comparable else "changed-scope",
              "lines": _delta(earlier["lines"], measured["lines"]) if comparable else None,
              "branches": _delta(earlier["branches"], measured["branches"]) if comparable else None,
              "assemblies": assemblies, "problems": [],
              "reason": None if comparable else "The policy's assemblies differ from the baseline's."}
    if floors is not None and comparable:
        for name, label, field in (("lines", "Line", "maximumLineDropPercentagePoints"),
                                   ("branches", "Branch", "maximumBranchDropPercentagePoints")):
            # WHY: A negative delta is a drop; the threshold is the largest drop that passes.
            if dropped_beyond(earlier[name], measured[name], floors[field]):
                result["problems"].append(f"{label} coverage dropped by {-result[name]:.2f} percentage points; "
                                          f"at most {floors[field]:.2f} are allowed.")

    return result


def class_counters(document: dict) -> dict[str, dict[str, tuple[dict, dict]]]:
    """Return the line and branch counters of every class by assembly and class name."""
    result: dict[str, dict[str, tuple[dict, dict]]] = {}
    for assembly in document["assemblies"]:
        classes = result.setdefault(assembly["name"], {})
        for entry in assembly["classes"]:
            lines = [Line(line["covered"], line["coveredBranches"], line["totalBranches"])
                     for file in entry["files"] for line in file["lines"]]
            classes[entry["name"]] = counts(lines)

    return result
