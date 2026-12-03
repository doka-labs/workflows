"""The pages, badges and assets of the quality dashboard inside the DocFX site of a repository.

Each page is a Markdown file with one HTML block: a static table of the
documentation release, which is readable without JavaScript, and the root
element the dashboard script fills. DocFX copies the data and asset files as
resources, so the dashboard is part of the one site the repository publishes.
"""

from __future__ import annotations

import html
import json
import shutil
from pathlib import Path

ASSETS = Path(__file__).parent / "assets"
# WHY: The pages in the order of the navigation; each names the view its script draws.
PAGES = (("index", "Overview", "overview"), ("coverage", "Coverage", "coverage"), ("history", "History", "history"),
         ("source", "Source", "source"), ("tests", "Tests", "tests"), ("gates", "Gates and provenance", "gates"))
# WHY: Badge colors only say how high a percentage is. Whether a release met its policy is the gate badge alone:
# every assembly has its own floors, so no color scale of one number can tell.
BADGE_COLORS = ((90, "#2e7d32"), (75, "#9e9d24"), (50, "#ef6c00"), (0, "#c62828"))
NEUTRAL = "#616161"


def percent_text(metric: dict | None) -> str:
    """Return a percentage with two decimals, or n/a without a measurement or a denominator."""
    return "n/a" if metric is None or metric["percent"] is None else f"{metric['percent']:.2f}%"


def counter_text(metric: dict | None) -> str:
    """Return covered/total, or n/a without a measurement."""
    return "n/a" if metric is None else f"{metric['covered']}/{metric['total']}"


def badge(label: str, value: str, color: str, title: str) -> str:
    """Return a static SVG badge without scripts, fonts or other external resources."""
    # WHY: The width follows the text length with a fixed advance per character, since a static file cannot
    # measure text; Verdana-like 11px glyphs average about 6.5px, and a wider badge only adds padding.
    left, right = 10 + int(6.5 * len(label)), 10 + int(6.5 * len(value))
    width = left + right
    label, value, title = html.escape(label), html.escape(value), html.escape(title)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="20" role="img" '
            f'aria-label="{title}"><title>{title}</title>'
            f'<rect width="{left}" height="20" fill="#424242"/>'
            f'<rect x="{left}" width="{right}" height="20" fill="{color}"/>'
            f'<g fill="#fff" font-family="Verdana,Geneva,sans-serif" font-size="11" text-anchor="middle">'
            f'<text x="{left / 2:g}" y="14">{label}</text><text x="{left + right / 2:g}" y="14">{value}</text>'
            f'</g></svg>\n')


def badges(catalog: dict) -> dict[str, str]:
    """Return the badge files for the documentation release."""
    release = next((item for item in catalog["releases"] if item["tag"] == catalog["documentationTag"]), None)
    measured = release is not None and release["evidence"] == "available"
    files = {}
    for name, label in (("lines", "line coverage"), ("branches", "branch coverage")):
        metric = release[name] if measured else None
        value = percent_text(metric)
        color = NEUTRAL if value == "n/a" else next(color for floor, color in BADGE_COLORS
                                                    if metric["percent"] >= floor)
        # WHY: A release without evidence shows n/a; an older, better value would read as the current one.
        files[f"{label.replace(' ', '-')}.svg"] = badge(label, value, color,
                                                        f"{label} of {catalog['documentationTag']}: {value}")

    # WHY: Evidence is published only for a release whose gates passed, so the badge is "passed" or "n/a".
    files["quality-gate.svg"] = badge("quality gate", "passed" if measured else "n/a",
                                      "#2e7d32" if measured else NEUTRAL,
                                      f"quality gate of {catalog['documentationTag']}: "
                                      f"{'passed' if measured else 'n/a'}")
    return files


def _table(headers: list[str], rows: list[list[str]]) -> str:
    """Return an HTML table of escaped cells."""
    head = "".join(f"<th>{html.escape(cell)}</th>" for cell in headers)
    body = "".join("<tr>" + "".join(f"<td>{html.escape(cell)}</td>" for cell in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def static_summary(view: str, catalog: dict, summary: dict | None) -> str:
    """Return the table a page shows without JavaScript, for the documentation release."""
    tag = html.escape(catalog["documentationTag"])
    if summary is None:
        return f"<p>{tag} was released without quality evidence.</p>"

    if view == "tests":
        return _table(["Test project", "Passed", "Skipped"],
                      [[item["assembly"], str(item["passed"]), str(item["skipped"])] for item in summary["tests"]])

    if view == "gates":
        return _table(["Gate", "Kind", "Result"],
                      [[gate["name"], gate["kind"], "passed"] for gate in summary["gates"]])

    if view == "history":
        return _table(["Release", "Line coverage", "Branch coverage"],
                      [[item["tag"], percent_text(item["lines"]), percent_text(item["branches"])]
                       for item in reversed(catalog["releases"])])

    return _table(["Assembly", "Lines", "Line coverage", "Branches", "Branch coverage", "Policy"],
                  [[item["name"], counter_text(item["lines"]), percent_text(item["lines"]),
                    counter_text(item["branches"]), percent_text(item["branches"]), item["status"]]
                   for item in summary["assemblies"]])


def page(title: str, view: str, catalog: dict, summary: dict | None) -> str:
    """Return the Markdown of one dashboard page."""
    # WHY: The whole content is one HTML block without a blank line inside, so Markdown passes it through as it is
    # (CommonMark HTML block, start condition 6); every value from evidence is escaped before it is placed in it.
    # https://spec.commonmark.org/0.31.2/#html-blocks
    # WHY: ECharts is loaded as a classic script from the site itself before the module that draws the charts; the
    # dashboard never fetches a script, a font or data from another host.
    return (f"# {title}\n\n"
            f'<div class="qd" id="qd-root" data-view="{view}">'
            f'<link rel="stylesheet" href="assets/quality.css">'
            f'<p class="qd-release">Release {html.escape(catalog["documentationTag"])}</p>'
            f'<div class="qd-static">{static_summary(view, catalog, summary)}</div>'
            f'<noscript><p>The interactive views need JavaScript; the table above shows the release.</p></noscript>'
            f'<script src="assets/vendor/echarts.min.js"></script>'
            f'<script type="module" src="assets/dashboard.js"></script>'
            f"</div>\n")


def write(stage: Path, catalog: dict) -> list[str]:
    """Write pages, navigation, badges and assets into the DocFX stage and attach them to its configuration."""
    target = stage / "quality"
    summary_path = target / "data" / "releases" / f"{catalog['documentationTag']}.json"
    summary = json.loads(summary_path.read_text(encoding="ascii")) if summary_path.is_file() else None
    lines = []
    for name, title, view in PAGES:
        (target / f"{name}.md").write_text(page(title, view, catalog, summary), encoding="utf-8")
        lines += [f"- name: {json.dumps(title)}", f"  href: {name}.md"]

    (target / "toc.yml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    for name, content in badges(catalog).items():
        (target / "badges").mkdir(exist_ok=True)
        (target / "badges" / name).write_text(content, encoding="utf-8")

    shutil.copytree(ASSETS, target / "assets", dirs_exist_ok=True)
    # WHY: DocFX builds only the files its configuration names: the pages and their table of contents as content,
    # everything else as resources that it copies unchanged.
    # https://dotnet.github.io/docfx/reference/docfx-json-reference.html
    path = stage / "docfx.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    config["build"]["content"].append({"files": ["quality/*.md", "quality/toc.yml"]})
    config["build"]["resource"].append({"files": ["quality/data/**", "quality/assets/**", "quality/badges/**"]})
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    toc = stage / "toc.yml"
    toc.write_text(toc.read_text(encoding="utf-8") + "- name: Quality\n  href: quality/\n", encoding="utf-8")
    return [name for name, _, _ in PAGES]
