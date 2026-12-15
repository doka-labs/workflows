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
ICONS = Path(__file__).parent / "icons"
# WHY: Badge colors only say how high a percentage is. Whether a release met its policy is the gate badge alone:
# every assembly has its own floors, so no color scale of one number can tell. Each step is the upper and the
# lower tone of a vertical gradient and the color of the text on it. The label pair and the tones of green,
# orange, red and grey are the ones of the workflow status badge of GitHub, so the badges match it in a README.
# https://docs.github.com/en/actions/how-tos/monitor-workflows/add-a-status-badge
# WHY: The text is dark on green and yellow and white on orange, red and grey. White on the yellow has a contrast
# of 1.43:1 and is hard to read; dark text reaches 4.68:1 or more on green and yellow. A palette that carries
# white text at 4.5:1 on every step (WCAG 2.2, 1.4.3) needs colors of nearly the same brightness, which a viewer
# with a red-green deficiency cannot tell apart, and dark text on orange and red was judged harder to read than
# white. So orange (2.47:1 to 3.49:1) and the upper red tone (3.73:1) stay below that ratio, like the status
# badge itself; the value is also in the title and the aria-label. The text color divides the steps a second
# time, independent of hue: dark for the two upper steps, white for the two lower ones.
# https://www.w3.org/TR/WCAG22/#contrast-minimum
DARK_TEXT, LIGHT_TEXT = "#24292E", "#fff"
BADGE_COLORS = ((90, ("#34D058", "#28A745", DARK_TEXT)), (75, ("#FFD33D", "#DBAB09", DARK_TEXT)),
                (50, ("#FB8532", "#E36209", LIGHT_TEXT)), (0, ("#EA4A5A", "#CB2431", LIGHT_TEXT)))
PASSED = BADGE_COLORS[0][1]
NEUTRAL = ("#959DA5", "#6A737D", LIGHT_TEXT)
LABEL = ("#444D56", "#24292E", LIGHT_TEXT)
# WHY: A static file cannot measure text, so every text gets the width Verdana gives it at 11px and textLength
# makes the viewer keep that width with any fallback font. The advances of the characters U+0020 to U+007E are
# read from the hmtx table of Verdana.ttf (2048 units per em, times 11 / 2048); for "coverage" they add up to
# 50.17, the 51 pixels shields.io reserves for that label.
VERDANA = (3.87, 4.33, 5.05, 9.0, 6.99, 11.84, 7.99, 2.95, 5.0, 5.0, 6.99, 9.0, 4.0, 5.0, 4.0, 5.0, 6.99, 6.99, 6.99,
           6.99, 6.99, 6.99, 6.99, 6.99, 6.99, 6.99, 5.0, 5.0, 9.0, 9.0, 9.0, 6.0, 11.0, 7.52, 7.54, 7.68, 8.48, 6.96,
           6.32, 8.53, 8.27, 4.63, 5.0, 7.62, 6.12, 9.27, 8.23, 8.66, 6.63, 8.66, 7.65, 7.52, 6.78, 8.05, 7.52, 10.88,
           7.54, 6.77, 7.54, 5.0, 5.0, 5.0, 9.0, 6.99, 6.99, 6.61, 6.85, 5.73, 6.85, 6.55, 3.87, 6.85, 6.96, 3.02,
           3.79, 6.51, 3.02, 10.7, 6.96, 6.68, 6.85, 6.85, 4.69, 5.73, 4.33, 6.96, 6.51, 9.0, 6.51, 6.51, 5.78, 6.98,
           5.0, 6.98, 9.0)
# WHY: A character outside the measured range gets the widest measured advance, so its text is never clipped.
WIDEST = max(VERDANA)
# WHY: The MIT license of the icons requires its copyright and permission notice in every copy. A badge is linked
# from a README as a single file, so it names the notice itself; the license text is published next to it.
ICON_LICENSE = "LICENSE-octicons.txt"
ICON_NOTICE = (f"<!-- Icon from Octicons, Copyright (c) GitHub Inc., MIT License; the license text is "
               f"{ICON_LICENSE} next to this file. -->")


def percent_text(metric: dict | None) -> str:
    """Return a percentage with two decimals, or n/a without a measurement or a denominator."""
    return "n/a" if metric is None or metric["percent"] is None else f"{metric['percent']:.2f}%"


def counter_text(metric: dict | None) -> str:
    """Return covered/total, or n/a without a measurement."""
    return "n/a" if metric is None else f"{metric['covered']}/{metric['total']}"


def text_width(text: str) -> float:
    """Return the width of a text in Verdana at 11px."""
    return sum(VERDANA[ord(character) - 32] if 32 <= ord(character) <= 126 else WIDEST for character in text)


def icon_paths(name: str) -> str:
    """Return the path elements of a vendored 16px icon."""
    text = (ICONS / f"{name}-16.svg").read_text(encoding="utf-8")
    return text[text.index(">") + 1:text.rindex("</svg>")]


def badge(label: str, value: str, tones: tuple[str, str, str], title: str, icon: str) -> str:
    """Return a static SVG badge without scripts, fonts or other external resources."""
    label_width, value_width = text_width(label), text_width(value)
    # WHY: 6px on each side of a text as in the workflow status badge; the 16px icon is drawn at 14px with 4px to
    # the label, so it stands 3px below the upper edge of the 20px badge.
    label_start = 6 + 14 + 4
    left = round(label_start + label_width + 6)
    width = round(left + 6 + value_width + 6)
    right = width - left
    label, value, title = html.escape(label), html.escape(value), html.escape(title)
    texts = ""
    # WHY: The copy one pixel lower is the text shadow of the workflow status badge; without it white text is
    # harder to read on the light upper tone of a gradient. Dark text gets a light shadow for the same reason on
    # the darker lower tone.
    for center, text, length, color in ((label_start + label_width / 2, label, label_width, LABEL[2]),
                                        (left + right / 2, value, value_width, tones[2])):
        shadow = 'fill="#010101" fill-opacity=".3"' if color == LIGHT_TEXT else 'fill="#fff" fill-opacity=".35"'
        texts += (f'<text x="{center:.2f}" y="15" {shadow} textLength="{length:.2f}" '
                  f'aria-hidden="true">{text}</text>'
                  f'<text x="{center:.2f}" y="14" fill="{color}" textLength="{length:.2f}">{text}</text>')

    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="20" role="img" '
            f'aria-label="{title}"><title>{title}</title>{ICON_NOTICE}<defs>'
            f'<linearGradient id="l" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{LABEL[0]}"/>'
            f'<stop offset="1" stop-color="{LABEL[1]}"/></linearGradient>'
            f'<linearGradient id="v" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{tones[0]}"/>'
            f'<stop offset="1" stop-color="{tones[1]}"/></linearGradient>'
            f'<clipPath id="r"><rect width="{width}" height="20" rx="3"/></clipPath></defs>'
            f'<g clip-path="url(#r)"><rect width="{left}" height="20" fill="url(#l)"/>'
            f'<rect x="{left}" width="{right}" height="20" fill="url(#v)"/></g>'
            f'<g transform="translate(6,3) scale(.875)" fill="#fff">{icon_paths(icon)}</g>'
            f'<g font-family="DejaVu Sans,Verdana,Geneva,sans-serif" font-size="11" text-anchor="middle">'
            f'{texts}</g></svg>\n')


def badges(catalog: dict) -> dict[str, str]:
    """Return the badge files for the documentation release."""
    release = next((item for item in catalog["releases"] if item["tag"] == catalog["documentationTag"]), None)
    measured = release is not None and release["evidence"] == "available"
    files = {}
    for name, label, icon in (("lines", "Line coverage", "code"), ("branches", "Branch coverage", "git-branch")):
        metric = release[name] if measured else None
        value = percent_text(metric)
        tones = NEUTRAL if value == "n/a" else next(tones for floor, tones in BADGE_COLORS
                                                    if metric["percent"] >= floor)
        # WHY: A release without evidence shows n/a; an older, better value would read as the current one.
        files[f"{label.lower().replace(' ', '-')}.svg"] = badge(
            label, value, tones, f"{label} of {catalog['documentationTag']}: {value}", icon)

    # WHY: Evidence is published only for a release whose gates passed, so the badge is "passed" or "n/a".
    files["quality-gate.svg"] = badge("Quality gate", "passed" if measured else "n/a",
                                      PASSED if measured else NEUTRAL,
                                      f"Quality gate of {catalog['documentationTag']}: "
                                      f"{'passed' if measured else 'n/a'}", "shield-check")
    return files


def _table(headers: list[str], rows: list[list[str]]) -> str:
    """Return an HTML table of escaped cells."""
    head = "".join(f"<th>{html.escape(cell)}</th>" for cell in headers)
    body = "".join("<tr>" + "".join(f"<td>{html.escape(cell)}</td>" for cell in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def test_rows(tests: list[dict]) -> list[list[str]]:
    """Return one table row per run of a test project, or one row with the sum when the runs are not recorded."""
    rows = []
    for item in tests:
        # WHY: A project runs once per database engine or target, so a sum over its runs reads as a number of
        # tests that no run has. Evidence written before 0.8.5 holds only that sum; its row says so.
        if all("run" in entry for entry in item["results"]):
            # WHY: A run is named by its artifact. The result file is added only where a project has two files
            # in one artifact, since the file names repeat from run to run.
            names = [entry["run"] for entry in item["results"]]
            rows += [[item["assembly"],
                      f"{entry['run']} ({entry['file']})" if names.count(entry["run"]) > 1 else entry["run"],
                      str(entry["passed"]), str(entry["skipped"])] for entry in item["results"]]
        else:
            rows.append([item["assembly"], f"sum of {len(item['results'])} run(s)", str(item["passed"]),
                         str(item["skipped"])])

    return rows


def static_summary(view: str, catalog: dict, summary: dict | None) -> str:
    """Return the table a page shows without JavaScript, for the documentation release."""
    tag = html.escape(catalog["documentationTag"])
    if summary is None:
        return f"<p>{tag} was released without quality evidence.</p>"

    if view == "tests":
        return _table(["Test project", "Run", "Passed", "Skipped"], test_rows(summary["tests"]))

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

    if catalog.get("reports"):
        # WHY: Only the index goes through Markdown. The title is text inside
        # an HTML block and the links stay relative to the project Pages path.
        # https://spec.commonmark.org/0.31.2/#html-blocks
        links = "".join(f'<li><a href="reports/{item["id"]}/index.html">{html.escape(item["title"])}</a></li>'
                        for item in catalog["reports"])
        index = (f'# Reports\n\nRelease {catalog["documentationTag"]}. These reports are not gate results.\n\n'
                 f'<ul>{links}</ul>\n')
        (target / "reports.md").write_text(index, encoding="utf-8")
        lines += ["- name: Reports", "  href: reports.md"]

    (target / "toc.yml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    for name, content in badges(catalog).items():
        (target / "badges").mkdir(exist_ok=True)
        (target / "badges" / name).write_text(content, encoding="utf-8")

    shutil.copyfile(ICONS / "LICENSE", target / "badges" / ICON_LICENSE)

    shutil.copytree(ASSETS, target / "assets", dirs_exist_ok=True)
    # WHY: DocFX builds only the files its configuration names: the pages and their table of contents as content,
    # everything else as resources that it copies unchanged.
    # https://dotnet.github.io/docfx/reference/docfx-json-reference.html
    path = stage / "docfx.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    config["build"]["content"].append({"files": ["quality/*.md", "quality/toc.yml"]})
    config["build"]["resource"].append({"files": ["quality/data/**", "quality/assets/**", "quality/badges/**"]})
    if catalog.get("reports"):
        config["build"]["resource"].append({"files": ["quality/reports/*/index.html"]})

    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    toc = stage / "toc.yml"
    toc.write_text(toc.read_text(encoding="utf-8") + "- name: Quality\n  href: quality/\n", encoding="utf-8")
    return [name for name, _, _ in PAGES]
