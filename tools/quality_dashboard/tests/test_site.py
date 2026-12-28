import base64
import contextlib
import hashlib
import io
import json
import math
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools.quality_dashboard import __main__ as command
from tools.quality_dashboard import fixture, projection, site
from tools.release_lines.github import GitHubError

SETTINGS = {"includePrereleases": True, "publishSourceText": False}


class StageTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.stage = Path(directory.name, ".docfx")
        self.stage.mkdir()
        (self.stage / "docfx.json").write_text(json.dumps({"build": {"content": [], "resource": []}}),
                                               encoding="utf-8")
        (self.stage / "toc.yml").write_text("items:\n- name: Overview\n  href: index.md\n", encoding="utf-8")
        self.data = self.stage / "quality" / "data"

    def project(self, entries=None, settings=SETTINGS, tag="v1.1.0"):
        return projection.write(self.data, fixture.REPOSITORY, entries or fixture.releases(), settings,
                                documentation_tag=tag)

    def read(self, path):
        return json.loads((self.data / path).read_text(encoding="ascii"))


class ProjectionTests(StageTestCase):
    def test_catalog_lists_every_release_in_version_order_with_its_totals(self):
        # Arrange
        entries = fixture.releases()

        # Act
        catalog = self.project(entries)

        # Assert
        self.assertEqual(
            [("v0.9.0", "unavailable", None), ("v1.0.0-rc.1", "available", 83), ("v1.0.0", "available", 83),
             ("v1.1.0", "available", 108)],
            [(item["tag"], item["evidence"], item["lines"]["covered"] if item["lines"] else None)
             for item in catalog["releases"]])

    def test_project_total_is_the_sum_of_the_assembly_counters(self):
        # Arrange
        self.project()

        # Act
        release = self.read("catalog.json")["releases"][3]

        # Assert
        self.assertEqual(({"covered": 108, "total": 136}, 100 * 108 / 136),
                         ({name: release["lines"][name] for name in ("covered", "total")},
                          release["lines"]["percent"]))

    def test_generated_classes_of_a_critical_class_are_marked_by_the_rule_of_the_evidence(self):
        shape = {"Doka.Core": {name: [(1, True, 0, 0)] for name in (
            "Doka.Core.Thing", "Doka.Core.Thing/<RunAsync>d__2", "Doka.Core.Thing/Nested")}}
        for rule, expected in ((True, ["Doka.Core.Thing", "Doka.Core.Thing/<RunAsync>d__2"]),
                               (False, ["Doka.Core.Thing"])):
            with self.subTest(rule=rule):
                # Arrange
                entry = fixture.entry("1.0.0", shape)
                measured = entry["evidence"]["coverage"]
                measured["evaluation"]["findings"].append(
                    {**measured["evaluation"]["findings"][0], "code": "COVERAGE_CLASS_THRESHOLD",
                     "class": "Doka.Core.Thing"})
                if not rule:
                    del measured["measurement"]["criticalClasses"]

                # Act
                summary, _ = projection.release_summary(entry)

                # Assert
                self.assertEqual(expected, [item["name"] for item in summary["assemblies"][0]["classes"]
                                            if item["critical"]])

    def test_counter_without_a_denominator_has_no_percentage(self):
        # Arrange
        counter = {"covered": 0, "total": 0}

        # Act
        metric = projection.metric(counter)

        # Assert
        self.assertIsNone(metric["percent"])

    def test_release_without_evidence_gets_no_data_file(self):
        # Arrange
        self.project()

        # Act
        written = sorted(path.name for path in (self.data / "releases").glob("*.json"))

        # Assert
        self.assertEqual(["v1.0.0-rc.1.json", "v1.0.0.json", "v1.1.0.json"], written)

    def test_class_counters_of_the_summary_equal_the_lines_of_the_detail_file(self):
        # Arrange
        self.project()
        summary = self.read("releases/v1.1.0.json")

        # Act
        detail = self.read("releases/v1.1.0/1.json")

        # Assert
        lines = detail["classes"][1]["files"][0]["lines"]
        self.assertEqual((summary["assemblies"][1]["classes"][1]["lines"]["total"],
                          summary["assemblies"][1]["classes"][1]["lines"]["covered"], "Fixture.Data.Store"),
                         (len(lines), sum(line[1] for line in lines), detail["classes"][1]["name"]))

    def test_pre_releases_are_left_out_when_the_settings_exclude_them(self):
        # Arrange
        settings = {"includePrereleases": False, "publishSourceText": False}

        # Act
        catalog = self.project(settings=settings)

        # Assert
        self.assertEqual(["v0.9.0", "v1.0.0", "v1.1.0"], [item["tag"] for item in catalog["releases"]])

    def test_pre_release_that_owns_the_site_is_shown_although_pre_releases_are_excluded(self):
        # Arrange
        settings = {"includePrereleases": False, "publishSourceText": False}

        # Act
        catalog = self.project(entries=fixture.releases()[:2], settings=settings, tag="v1.0.0-rc.1")

        # Assert
        self.assertEqual(["v0.9.0", "v1.0.0-rc.1"], [item["tag"] for item in catalog["releases"]])

    def test_tag_that_could_leave_the_data_directory_fails(self):
        # Arrange
        entries = fixture.releases()
        entries[1]["tag"] = "v1/../../x"

        # Act
        with self.assertRaises(projection.ProjectionError) as raised:
            self.project(entries)

        # Assert
        self.assertEqual("The tag v1/../../x cannot name a data file.", str(raised.exception))

    def test_source_text_is_written_by_blob_only_when_the_settings_publish_it(self):
        # Arrange
        def run(command, **options):
            class Completed:
                returncode, stdout = 0, b"first\nsecond\n"

            return Completed()

        # Act
        projection.write(self.data, fixture.REPOSITORY, fixture.releases()[1:2],
                         {"includePrereleases": True, "publishSourceText": True},
                         documentation_tag="v1.0.0-rc.1", root=self.stage, run=run)

        # Assert
        blob = f"{1:040x}"
        self.assertEqual({"schemaVersion": 1, "kind": "doka.dashboard.source", "blob": blob,
                          "lines": ["first", "second"]}, self.read(f"sources/{blob}.json"))

    def test_source_file_above_the_size_bound_is_not_published(self):
        # Arrange
        def run(command, **options):
            class Completed:
                returncode, stdout = 0, b"x" * (projection.MAX_SOURCE_BYTES + 1)

            return Completed()

        # Act
        texts = projection.source_texts(self.stage, fixture.releases()[1:2], run=run)

        # Assert
        self.assertEqual({}, texts)


class SiteTests(StageTestCase):
    def write(self, **options):
        catalog = self.project(**options)
        site.write(self.stage, catalog)
        return catalog

    def test_pages_and_navigation_are_attached_to_the_docfx_stage(self):
        # Arrange
        self.write()

        # Act
        config = json.loads((self.stage / "docfx.json").read_text(encoding="utf-8"))

        # Assert
        self.assertEqual(
            ([{"files": ["quality/*.md", "quality/toc.yml"]}],
             [{"files": ["quality/data/**", "quality/assets/**", "quality/badges/**"]}],
             "items:\n- name: Overview\n  href: index.md\n- name: Quality\n  href: quality/\n",
             ["coverage.md", "gates.md", "history.md", "index.md", "source.md", "tests.md"]),
            (config["build"]["content"], config["build"]["resource"],
             (self.stage / "toc.yml").read_text(encoding="utf-8"),
             sorted(path.name for path in (self.stage / "quality").glob("*.md"))))

    def test_page_shows_the_documentation_release_without_javascript(self):
        # Arrange
        self.write()

        # Act
        text = (self.stage / "quality" / "coverage.md").read_text(encoding="utf-8")

        # Assert
        self.assertIn("<td>Fixture.Core</td><td>60/64</td><td>93.75%</td>", text)

    def test_page_of_a_release_without_evidence_says_so(self):
        # Arrange
        self.write(entries=fixture.releases()[:1], tag="v0.9.0")

        # Act
        text = (self.stage / "quality" / "index.md").read_text(encoding="utf-8")

        # Assert
        self.assertIn("<p>v0.9.0 was released without quality evidence.</p>", text)

    def test_name_from_evidence_is_escaped_in_the_page(self):
        # Arrange
        cells = [["Calc/<LaterAsync>d__2", "<script>alert(1)</script>"]]

        # Act
        text = site._table(["Class", "Note"], cells)

        # Assert
        self.assertIn("<td>Calc/&lt;LaterAsync&gt;d__2</td><td>&lt;script&gt;alert(1)&lt;/script&gt;</td>", text)

    def test_page_is_one_html_block_without_a_blank_line(self):
        # Arrange
        self.write()

        # Act
        text = (self.stage / "quality" / "tests.md").read_text(encoding="utf-8")

        # Assert
        self.assertEqual(("# Tests", "", 1), (text.split("\n")[0], text.split("\n")[1],
                                             len([line for line in text.split("\n")[2:] if line])))

    def test_tests_page_names_the_run_in_its_static_table(self):
        # Arrange
        self.write()

        # Act
        text = (self.stage / "quality" / "tests.md").read_text(encoding="utf-8")
        headers = re.findall(r"<th>([^<]*)</th>", text)

        # Assert
        self.assertEqual(["Test project", "Run", "Passed", "Skipped"], headers)

    def test_test_rows_show_every_run_of_a_project_with_its_own_counts(self):
        # Arrange
        tests = [{"assembly": "Doka.Example.Tests", "passed": 5, "skipped": 1, "results": [
            {"file": "integration.trx", "sha256": "1" * 64, "run": "test-results-mysql84", "passed": 3, "skipped": 0},
            {"file": "integration.trx", "sha256": "2" * 64, "run": "test-results-mariadb118", "passed": 2,
             "skipped": 1}]}]

        # Act
        rows = site.test_rows(tests)

        # Assert
        self.assertEqual([["Doka.Example.Tests", "test-results-mysql84", "3", "0"],
                          ["Doka.Example.Tests", "test-results-mariadb118", "2", "1"]], rows)

    def test_test_rows_name_the_result_file_where_one_run_holds_two_files_of_a_project(self):
        # Arrange
        tests = [{"assembly": "Doka.Example.Tests", "passed": 5, "skipped": 0, "results": [
            {"file": "first.trx", "sha256": "1" * 64, "run": "test-results", "passed": 3, "skipped": 0},
            {"file": "second.trx", "sha256": "2" * 64, "run": "test-results", "passed": 2, "skipped": 0}]}]

        # Act
        rows = site.test_rows(tests)

        # Assert
        self.assertEqual([["Doka.Example.Tests", "test-results (first.trx)", "3", "0"],
                          ["Doka.Example.Tests", "test-results (second.trx)", "2", "0"]], rows)

    def test_test_rows_name_a_sum_when_the_runs_are_not_recorded(self):
        # Arrange
        tests = [{"assembly": "Doka.Example.Tests", "passed": 5, "skipped": 1, "results": [
            {"file": "integration.trx", "sha256": "1" * 64}, {"file": "integration.trx", "sha256": "2" * 64}]}]

        # Act
        rows = site.test_rows(tests)

        # Assert
        self.assertEqual([["Doka.Example.Tests", "sum of 2 run(s)", "5", "1"]], rows)

    def test_badges_show_the_documentation_release(self):
        # Arrange
        self.write()

        # Act
        badge = (self.stage / "quality" / "badges" / "line-coverage.svg").read_text(encoding="utf-8")

        # Assert
        self.assertIn("<title>Line coverage of v1.1.0: 79.41%</title>", badge)

    def test_badge_of_a_release_without_evidence_shows_no_older_value(self):
        # Arrange
        self.write(entries=fixture.releases()[:1], tag="v0.9.0")

        # Act
        badges = {name: (self.stage / "quality" / "badges" / name).read_text(encoding="utf-8")
                  for name in ("line-coverage.svg", "quality-gate.svg")}

        # Assert
        self.assertTrue(all(">n/a</text>" in text for text in badges.values()))

    def test_badge_has_no_script_and_no_external_resource(self):
        # Arrange
        text = site.badge("Line coverage", "<b>&", site.NEUTRAL, 'a "title"', "code")

        # Act
        risky = [word for word in ("<script", "href", "<b>", "@import") if word in text]
        references = set(re.findall(r"url\(([^)]*)\)", text))

        # Assert
        self.assertEqual(([], {"#l", "#v", "#r"}), (risky, references))

    def test_badges_are_published_with_the_license_of_their_icons(self):
        # Arrange
        self.write()
        badges = self.stage / "quality" / "badges"

        # Act
        license_text = (badges / site.ICON_LICENSE).read_bytes()
        notices = [site.ICON_NOTICE in path.read_text(encoding="utf-8") for path in sorted(badges.glob("*.svg"))]

        # Assert
        self.assertEqual(((site.ICONS / "LICENSE").read_bytes(), [True, True, True]), (license_text, notices))

    def test_badge_is_rounded_with_a_gradient_in_both_halves_and_its_icon(self):
        # Arrange
        icon = site.icon_paths("git-branch")

        # Act
        text = site.badge("Branch coverage", "82.47%", ("#FFD33D", "#DBAB09", site.DARK_TEXT), "title", "git-branch")

        # Assert
        self.assertEqual((True, True, True, True),
                         ('rx="3"' in text, 'stop-color="#444D56"' in text and 'stop-color="#24292E"' in text,
                          'stop-color="#FFD33D"' in text and 'stop-color="#DBAB09"' in text, icon in text))

    def test_badge_reserves_the_measured_text_widths(self):
        # Arrange
        label, value = "Line coverage", "93.53%"

        # Act
        text = site.badge(label, value, site.PASSED, "title", "code")

        # Assert
        self.assertEqual((1, 1, 'width="163"'),
                         (text.count(f'fill="#fff" textLength="{site.text_width(label):.2f}">{label}<'),
                          text.count(f'fill="#24292E" textLength="{site.text_width(value):.2f}">{value}<'),
                          re.search(r'width="\d+"', text).group(0)))

    def test_text_width_agrees_with_the_width_shields_io_reserves(self):
        # Arrange
        text = "coverage"

        # Act
        width = site.text_width(text)

        # Assert
        self.assertEqual(51, math.ceil(width))

    def test_text_width_of_an_unmeasured_character_is_the_widest_advance(self):
        # Arrange
        text = "\u00e4"

        # Act
        width = site.text_width(text)

        # Assert
        self.assertEqual(site.WIDEST, width)

    def test_badge_text_meets_the_contrast_the_steps_are_chosen_for(self):
        # Arrange
        def luminance(color):
            color = color.lstrip("#")
            color = "".join(2 * character for character in color) if len(color) == 3 else color
            parts = [int(color[index:index + 2], 16) / 255 for index in (0, 2, 4)]
            linear = [part / 12.92 if part <= 0.03928 else ((part + 0.055) / 1.055) ** 2.4 for part in parts]
            return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

        def contrast(first, second):
            lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
            return (lighter + 0.05) / (darker + 0.05)

        # Act
        ratios = [min(contrast(top, text), contrast(bottom, text)) for _, (top, bottom, text) in site.BADGE_COLORS]

        # Assert
        self.assertEqual([True, True, False, False], [ratio >= 4.5 for ratio in ratios])
        self.assertEqual(["4.68", "6.87", "2.47", "3.73"], [f"{ratio:.2f}" for ratio in ratios])

    def test_no_measurement_and_a_low_step_have_white_text_with_a_dark_shadow(self):
        # Arrange
        tones = site.NEUTRAL

        # Act
        text = site.badge("Line coverage", "n/a", tones, "title", "code")

        # Assert
        self.assertEqual((1, 2), (text.count(f'fill="#fff" textLength="{site.text_width("n/a"):.2f}">n/a<'),
                                  text.count('fill="#010101" fill-opacity=".3"')))

    def test_badge_color_follows_the_percentage_steps(self):
        # Arrange
        cases = {95.0: ("#34D058", "#24292E"), 90.0: ("#34D058", "#24292E"), 89.99: ("#FFD33D", "#24292E"),
                 75.0: ("#FFD33D", "#24292E"), 74.99: ("#FB8532", "#fff"), 50.0: ("#FB8532", "#fff"),
                 49.99: ("#EA4A5A", "#fff"), 0.0: ("#EA4A5A", "#fff")}

        # Act
        tones = {}
        for percent in cases:
            metric = {"percent": percent, "covered": 1, "total": 1}
            catalog = {"documentationTag": "v1.0.0",
                       "releases": [{"tag": "v1.0.0", "evidence": "available", "lines": metric, "branches": metric}]}
            badge = site.badges(catalog)["line-coverage.svg"]
            tones[percent] = (re.search(r'id="v".*?stop-color="(#[0-9A-F]{6})"', badge).group(1),
                              re.findall(r'y="14" fill="(#[0-9A-Fa-f]+)"', badge)[1])

        # Assert
        self.assertEqual(cases, tones)

    def test_badges_have_capitalized_labels_and_lower_case_file_names(self):
        # Arrange
        self.write()

        # Act
        labels = {path.name: re.search(r">([A-Z][a-z]+ [a-z]+)</text>", path.read_text(encoding="utf-8")).group(1)
                  for path in sorted((self.stage / "quality" / "badges").glob("*.svg"))}

        # Assert
        self.assertEqual({"branch-coverage.svg": "Branch coverage", "line-coverage.svg": "Line coverage",
                          "quality-gate.svg": "Quality gate"}, labels)


class VendorTests(unittest.TestCase):
    def test_vendored_chart_library_is_the_reviewed_file(self):
        # Arrange
        vendor = site.ASSETS / "vendor"
        lock = json.loads((vendor / "echarts.lock.json").read_text(encoding="utf-8"))

        # Act
        digests = {name: hashlib.sha256((vendor / name).read_bytes()).hexdigest() for name in lock["files"]}

        # Assert
        self.assertEqual({name: entry["sha256"] for name, entry in lock["files"].items()}, digests)

    def test_vendored_icons_are_the_reviewed_files_with_their_license(self):
        # Arrange
        lock = json.loads((site.ICONS / "octicons.lock.json").read_text(encoding="utf-8"))

        # Act
        digests = {name: hashlib.sha256((site.ICONS / name).read_bytes()).hexdigest() for name in lock["files"]}
        present = sorted(path.name for path in site.ICONS.iterdir())

        # Assert
        self.assertEqual(({name: entry["sha256"] for name, entry in lock["files"].items()},
                          ["LICENSE", "code-16.svg", "git-branch-16.svg", "octicons.lock.json",
                           "shield-check-16.svg"]), (digests, present))


class VerifySiteTests(StageTestCase):
    def built(self):
        site.write(self.stage, self.project())
        output = self.stage / "_site" / "quality"
        output.mkdir(parents=True)
        for name in ("data", "assets", "badges"):
            (self.stage / "quality" / name).rename(output / name)

        for name, _, _ in site.PAGES:
            (output / f"{name}.html").write_text("<html></html>", encoding="utf-8")

        return self.stage / "_site"

    def test_complete_site_passes(self):
        # Arrange
        directory = self.built()

        # Act
        report = command.verify_site(directory)

        # Assert
        self.assertTrue(report.startswith("4 releases, "))

    def test_site_without_a_detail_file_fails(self):
        # Arrange
        directory = self.built()
        (directory / "quality" / "data" / "releases" / "v1.1.0" / "1.json").unlink()

        # Act
        with self.assertRaises(projection.ProjectionError) as raised:
            command.verify_site(directory)

        # Assert
        self.assertEqual("The built site lacks: quality/data/releases/v1.1.0/1.json.", str(raised.exception))

    def test_site_with_a_changed_chart_library_fails(self):
        # Arrange
        directory = self.built()
        (directory / "quality" / "assets" / "vendor" / "echarts.min.js").write_text("alert(1)", encoding="utf-8")

        # Act
        with self.assertRaises(projection.ProjectionError) as raised:
            command.verify_site(directory)

        # Assert
        self.assertEqual("echarts.min.js differs from the reviewed ECharts 6.1.0 file.", str(raised.exception))

    def test_site_without_the_license_of_the_badge_icons_fails(self):
        # Arrange
        directory = self.built()
        (directory / "quality" / "badges" / site.ICON_LICENSE).unlink()

        # Act
        with self.assertRaises(projection.ProjectionError) as raised:
            command.verify_site(directory)

        # Assert
        self.assertEqual(f"The built site lacks: quality/badges/{site.ICON_LICENSE}.", str(raised.exception))

    def test_site_with_a_changed_license_of_the_badge_icons_fails(self):
        # Arrange
        directory = self.built()
        (directory / "quality" / "badges" / site.ICON_LICENSE).write_text("MIT", encoding="utf-8")

        # Act
        with self.assertRaises(projection.ProjectionError) as raised:
            command.verify_site(directory)

        # Assert
        self.assertEqual(f"{site.ICON_LICENSE} differs from the license of the vendored icons.",
                         str(raised.exception))


class ReleaseApi:
    def __init__(self, releases, settings=None):
        self.releases, self.settings, self.assets, self.routes = releases, settings, {}, []
        self.repository = {"default_branch": "main"}

    def request(self, route, *arguments, **options):
        self.routes.append(route)
        if "/contents/" in route:
            if self.settings is None:
                raise GitHubError("GitHub request returned an unsuccessful HTTP status.", code="github_http_error",
                                  http_status=404)

            return {"content": base64.b64encode(json.dumps(self.settings).encode("utf-8")).decode("ascii")}

        if "/assets" in route:
            assets = self.assets.get(route.split("/releases/")[1].split("/")[0], [])
            page = int(route.split("&page=")[1])

            return assets[(page - 1) * 100:page * 100]

        if route == "repos/doka-labs/Example":
            return self.repository

        return self.releases if route.endswith("page=1") else []


def release(tag, identity=1, prerelease=False):
    return {"id": identity, "tag_name": tag, "draft": False, "immutable": True, "prerelease": prerelease,
            "published_at": "2026-12-01T00:00:00Z"}


ENABLED = {"schemaVersion": 1, "enabled": True, "includePrereleases": True, "publishSourceText": False}


MANIFEST = {"schemaVersion": 1, "repository": "doka-labs/Example", "tag": "v2.0.0", "version": "2.0.0",
            "commit": "c" * 40, "tree": "e" * 40, "sourceRef": "refs/heads/main"}


class Owner:
    """A fake of the owner release's manifest download and of its two attestations."""

    def __init__(self, configurations=("Shipping",)):
        self.configurations = configurations

    def download(self, repository, asset):
        return json.dumps(MANIFEST).encode("ascii")

    def verify(self, subject, repository, predicate_type, **options):
        predicate = {"commit": MANIFEST["commit"], "version": MANIFEST["version"],
                     "snapshot": {"qualificationOnly": False},
                     "packageValidation": [{"package": f"P{index}", "configuration": name}
                                           for index, name in enumerate(self.configurations)]}
        return [{"runId": 7, "attempt": 1, "predicate": predicate, "subjects": {}}]


class RepositorySettingsTests(unittest.TestCase):
    def test_settings_come_from_the_default_branch(self):
        # Arrange
        api = ReleaseApi([], ENABLED)

        # Act
        settings = command.repository_settings(api, "doka-labs/Example")

        # Assert
        self.assertEqual((ENABLED, ["repos/doka-labs/Example/contents/.github/quality-dashboard.json"]),
                         (settings, api.routes))

    def test_repository_without_the_file_has_no_dashboard(self):
        # Arrange
        api = ReleaseApi([])

        # Act
        settings = command.repository_settings(api, "doka-labs/Example")

        # Assert
        self.assertIsNone(settings)

    def test_another_request_failure_is_not_read_as_a_missing_file(self):
        # Arrange
        class Failing:
            def request(self, route, *arguments, **options):
                raise GitHubError("GitHub request returned an unsuccessful HTTP status.", code="github_http_error",
                                  http_status=500)

        # Act
        with self.assertRaises(GitHubError) as raised:
            command.repository_settings(Failing(), "doka-labs/Example")

        # Assert
        self.assertEqual(500, raised.exception.http_status)

    def test_response_without_content_fails(self):
        # Arrange
        class Directory:
            def request(self, route, *arguments, **options):
                return [{"name": "quality-dashboard.json"}]

        # Act
        with self.assertRaises(command.config.ConfigError) as raised:
            command.repository_settings(Directory(), "doka-labs/Example")

        # Assert
        self.assertEqual("Cannot read quality-dashboard.json from the default branch.", str(raised.exception))

    def test_build_takes_the_settings_from_the_default_branch_and_not_from_the_checkout(self):
        # Arrange
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / ".github").mkdir()
        (root / ".github" / "quality-dashboard.json").write_text(json.dumps(ENABLED), encoding="utf-8")
        api = ReleaseApi([])

        # Act
        with mock.patch.object(command, "GitHub", return_value=api), mock.patch.dict("os.environ", {}, clear=True):
            code = command.main(["build", "--repository", "doka-labs/Example", "--root", str(root),
                                 "--stage", str(root / ".docfx"), "--tag", "v1.0.0"])

        # Assert
        self.assertEqual((0, False), (code, (root / ".docfx").exists()))


class PlanTests(unittest.TestCase):
    def test_owner_configuration_rejects_a_boolean_manifest_version(self):
        # Arrange
        api = ReleaseApi([release("v2.0.0", 2)], ENABLED)
        owner = Owner()
        owner.download = mock.Mock(return_value=json.dumps({**MANIFEST, "schemaVersion": True}).encode("ascii"))

        # Act
        with self.assertRaises(command.PublicationError) as raised:
            self.plan(api, "v2.0.0", owner)

        # Assert
        self.assertIn("schemaVersion", str(raised.exception))

    def plan(self, api, tag, owner=None):
        owner = owner or Owner()
        api.assets["2"] = [{"id": 5, "name": "candidate.json", "size": 1}]
        return command.plan(api, "doka-labs/Example", tag, "Release", verify=owner.verify, download=owner.download)

    def test_highest_stable_release_builds_only_itself(self):
        # Arrange
        api = ReleaseApi([release("v1.0.0"), release("v1.1.0", 2)], ENABLED)

        # Act
        builds = self.plan(api, "v1.1.0", Owner(configurations=()))

        # Assert
        self.assertEqual([{"tag": "v1.1.0", "configuration": "Release", "role": "released"}], builds)

    def test_published_tag_is_built_in_its_recorded_configuration_not_in_the_callers(self):
        # Arrange
        api = ReleaseApi([release("v1.0.0"), release("v1.1.0", 2)], ENABLED)

        # Act
        builds = self.plan(api, "v1.1.0", Owner(configurations=("Shipping",)))

        # Assert
        self.assertEqual([{"tag": "v1.1.0", "configuration": "Shipping", "role": "released"}], builds)

    def test_published_tag_packed_in_several_configurations_fails(self):
        # Arrange
        api = ReleaseApi([release("v1.0.0"), release("v1.1.0", 2)], ENABLED)

        # Act
        with self.assertRaises(command.catalog.CatalogError) as raised:
            self.plan(api, "v1.1.0", Owner(configurations=("Release", "Shipping")))

        # Assert
        self.assertEqual("v1.1.0 packed its packages in several configurations: Release, Shipping.",
                         str(raised.exception))

    def test_maintenance_release_also_builds_the_owner_in_the_owners_recorded_configuration(self):
        for settings in (ENABLED, {**ENABLED, "reportLinkHosts": ["github.com"]}):
            with self.subTest(settings=settings):
                # Arrange
                api = ReleaseApi([release("v1.0.1"), release("v2.0.0", 2)], settings)

                # Act
                builds = self.plan(api, "v1.0.1")

                # Assert
                self.assertEqual([{"tag": "v1.0.1", "configuration": "Release", "role": "released"},
                                  {"tag": "v2.0.0", "configuration": "Shipping", "role": "owner"}], builds)

    def test_owner_without_a_recorded_configuration_is_built_in_the_callers(self):
        # Arrange
        api = ReleaseApi([release("v1.0.1"), release("v2.0.0", 2)], ENABLED)

        # Act
        builds = self.plan(api, "v1.0.1", Owner(configurations=()))

        # Assert
        self.assertEqual({"tag": "v2.0.0", "configuration": "Release", "role": "owner"}, builds[1])

    def test_owner_packed_in_several_configurations_fails(self):
        # Arrange
        api = ReleaseApi([release("v1.0.1"), release("v2.0.0", 2)], ENABLED)

        # Act
        with self.assertRaises(command.catalog.CatalogError) as raised:
            self.plan(api, "v1.0.1", Owner(configurations=("Release", "Shipping")))

        # Assert
        self.assertEqual("v2.0.0 packed its packages in several configurations: Release, Shipping.",
                         str(raised.exception))

    def test_owner_released_before_the_dashboard_was_enabled_is_built_again(self):
        # Arrange
        api = ReleaseApi([release("v1.0.1"), release("v2.0.0", 2)], ENABLED)

        # Act
        self.plan(api, "v1.0.1")

        # Assert
        self.assertEqual(["repos/doka-labs/Example/contents/.github/quality-dashboard.json"],
                         [route for route in api.routes if "/contents/" in route])

    def test_maintenance_release_builds_only_itself_when_the_owner_has_no_dashboard(self):
        # Arrange
        api = ReleaseApi([release("v1.0.1"), release("v2.0.0", 2)], None)

        # Act
        builds = self.plan(api, "v1.0.1")

        # Assert
        self.assertEqual([{"tag": "v1.0.1", "configuration": "Release", "role": "released"}], builds)

    def test_pre_release_after_a_stable_release_also_builds_the_stable_owner(self):
        # Arrange
        api = ReleaseApi([release("v2.0.0", 2), release("v2.1.0-rc.1", 3, prerelease=True)], ENABLED)

        # Act
        builds = self.plan(api, "v2.1.0-rc.1")

        # Assert
        self.assertEqual(["v2.1.0-rc.1", "v2.0.0"], [item["tag"] for item in builds])

    def test_first_pre_release_builds_only_itself(self):
        # Arrange
        api = ReleaseApi([release("v1.0.0-rc.1", prerelease=True)], ENABLED)

        # Act
        builds = self.plan(api, "v1.0.0-rc.1")

        # Assert
        self.assertEqual([{"tag": "v1.0.0-rc.1", "configuration": "Release", "role": "released"}], builds)

    def test_release_missing_from_a_lagging_list_is_still_built(self):
        # Arrange
        api = ReleaseApi([release("v1.0.0")], None)

        # Act
        builds = self.plan(api, "v2.0.0")

        # Assert
        self.assertEqual("v2.0.0", builds[0]["tag"])

    def test_run_that_does_not_deploy_builds_only_its_own_tag(self):
        # Arrange
        api = ReleaseApi([release("v1.0.1"), release("v2.0.0", 2)], ENABLED)

        # Act
        builds = command.plan(api, "doka-labs/Example", "v1.0.1", "Release", deploys=False)

        # Assert
        self.assertEqual([{"tag": "v1.0.1", "configuration": "Release", "role": "released"}], builds)

    def test_run_that_does_not_deploy_builds_its_tag_in_the_recorded_configuration(self):
        # Arrange
        api = ReleaseApi([release("v2.0.0"), release("v1.0.1", 2)], ENABLED)
        owner = Owner(configurations=("Shipping",))
        api.assets["2"] = [{"id": 5, "name": "candidate.json", "size": 1}]

        # Act
        builds = command.plan(api, "doka-labs/Example", "v1.0.1", "Release", verify=owner.verify,
                              download=owner.download, deploys=False)

        # Assert
        self.assertEqual([{"tag": "v1.0.1", "configuration": "Shipping", "role": "released"}], builds)


class PlanCommandTests(unittest.TestCase):
    def run_plan(self, api, tag, *reference):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output"
            with mock.patch.object(command, "GitHub", return_value=api), \
                    mock.patch.dict("os.environ", {"GITHUB_OUTPUT": str(output)}, clear=True):
                code = command.main(["plan", "--repository", "doka-labs/Example", "--tag", tag,
                                     "--pack-configuration", "Release", *reference])

            return code, dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())

    def test_run_on_a_maintenance_branch_hands_the_deployment_over(self):
        # Arrange
        api = ReleaseApi([release("v1.0.1"), release("v2.0.0", 2)], ENABLED)

        # Act
        code, outputs = self.run_plan(api, "v1.0.1", "--ref", "refs/heads/maintenance/1.x")

        # Assert
        self.assertEqual((0, "true", "main", [{"tag": "v1.0.1", "configuration": "Release", "role": "released"}]),
                         (code, outputs["handoff"], outputs["default-branch"], json.loads(outputs["builds"])))

    def test_run_on_the_default_branch_deploys_itself(self):
        # Arrange
        api = ReleaseApi([release("v1.0.0")], ENABLED)

        # Act
        code, outputs = self.run_plan(api, "v1.0.0", "--ref", "refs/heads/main")

        # Assert
        self.assertEqual((0, "false", "main"), (code, outputs["handoff"], outputs["default-branch"]))

    def test_run_on_a_branch_named_like_the_default_branch_suffix_hands_over(self):
        # Arrange
        api = ReleaseApi([release("v1.0.0")], ENABLED)

        # Act
        code, outputs = self.run_plan(api, "v1.0.0", "--ref", "refs/heads/feature/main")

        # Assert
        self.assertEqual((0, "true"), (code, outputs["handoff"]))

    def test_tag_ref_named_like_the_default_branch_hands_over(self):
        # Arrange
        api = ReleaseApi([release("v1.0.0")], ENABLED)

        # Act
        code, outputs = self.run_plan(api, "v1.0.0", "--ref", "refs/tags/main")

        # Assert
        self.assertEqual((0, "true"), (code, outputs["handoff"]))

    def test_plan_without_a_ref_deploys_as_before(self):
        # Arrange
        api = ReleaseApi([release("v1.0.0")], ENABLED)

        # Act
        code, outputs = self.run_plan(api, "v1.0.0")

        # Assert
        self.assertEqual((0, "false"), (code, outputs["handoff"]))

    def test_unreadable_default_branch_fails_the_plan(self):
        # Arrange
        api = ReleaseApi([release("v1.0.0")], ENABLED)
        api.repository = {}

        # Act
        with self.assertRaises(command.catalog.CatalogError) as raised:
            command.default_branch(api, "doka-labs/Example")

        # Assert
        self.assertEqual("Cannot read the default branch of the repository.", str(raised.exception))


class DeploymentTests(StageTestCase):
    def build(self, api):
        output = self.stage.parent / "output"
        output.write_text("", encoding="ascii")

        with (mock.patch.object(command, "GitHub", return_value=api),
              mock.patch.dict("os.environ", {"GITHUB_OUTPUT": str(output)}),
              contextlib.redirect_stdout(io.StringIO())):
            code = command.main(["build", "--repository", "doka-labs/Example", "--root", str(self.stage.parent),
                                 "--stage", str(self.stage), "--tag", "v1.0.0"])

        self.assertEqual(0, code)
        values = dict(line.split("=", 1) for line in output.read_text(encoding="ascii").splitlines())

        return values["fingerprint"]

    def recheck(self, api, digest):
        # WHY: Expected refusals emit GitHub error annotations. Check the message here instead of annotating CI.
        with (mock.patch.object(command, "GitHub", return_value=api),
              contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as errors):
            code = command.main(["fingerprint", "--repository", "doka-labs/Example", "--expect", digest])

        return code, errors.getvalue()

    def test_only_the_settings_used_to_build_the_site_allow_deployment(self):
        cases = [
            ({**ENABLED, "publishSourceText": True}, ENABLED, 1),
            (ENABLED, {**ENABLED, "publishSourceText": True}, 1),
            (ENABLED, {**ENABLED, "includePrereleases": False}, 1),
            (ENABLED, {**ENABLED, "reportLinkHosts": ["github.com"]}, 1),
            ({**ENABLED, "reportLinkHosts": ["github.com"]}, ENABLED, 1),
            ({**ENABLED, "reportLinkHosts": ["github.com"]}, {**ENABLED, "reportLinkHosts": ["github.com"]}, 0),
            (ENABLED, command.config.DISABLED, 1),
            (command.config.DISABLED, ENABLED, 1),
            (ENABLED, None, 1),
            (None, ENABLED, 1),
            (command.config.DISABLED, None, 1),
            (None, None, 0),
            (command.config.DISABLED, command.config.DISABLED, 0),
            (ENABLED, ENABLED, 0),
        ]

        for built, current, expected in cases:
            with self.subTest(built=built, current=current):
                # Arrange
                api = ReleaseApi([release("v1.0.0")], built)
                digest = self.build(api)
                api.settings = current

                # Act
                code, errors = self.recheck(api, digest)

                # Assert
                self.assertEqual(expected, code)
                self.assertEqual(bool(expected), "fingerprint" in errors)
                self.assertEqual(2, sum("/contents/" in route for route in api.routes))

    def test_missing_build_output_cannot_confirm_the_site(self):
        # Arrange
        api = ReleaseApi([], None)

        # Act
        code, errors = self.recheck(api, "")

        # Assert
        self.assertEqual(1, code)
        self.assertIn("fingerprint", errors)


class FingerprintTests(unittest.TestCase):
    def assets(self, count):
        api = ReleaseApi([release("v1.0.0")], ENABLED)
        api.assets["1"] = [{"id": number, "name": f"{number}.json", "size": 1, "digest": "sha256:" + "a" * 64}
                           for number in range(count)]

        return api

    def test_fingerprint_covers_the_last_asset_across_page_boundaries(self):
        for count in (99, 100, 101, 999, 1000):
            with self.subTest(count=count):
                # Arrange
                api = self.assets(count)
                before = command.fingerprint(api, "doka-labs/Example", ENABLED)
                api.assets["1"][-1]["digest"] = "sha256:" + "b" * 64

                # Act
                after = command.fingerprint(api, "doka-labs/Example", ENABLED)

                # Assert
                self.assertNotEqual(before, after)

    def test_listing_beyond_the_release_limit_is_not_silently_truncated(self):
        # Arrange
        api = self.assets(1001)

        # Act
        with self.assertRaises(command.PublicationError) as raised:
            command.fingerprint(api, "doka-labs/Example", ENABLED)

        # Assert
        self.assertIn("1000", str(raised.exception))

    def test_reordering_assets_across_pages_keeps_the_fingerprint(self):
        # Arrange
        api = self.assets(101)
        before = command.fingerprint(api, "doka-labs/Example", ENABLED)
        api.assets["1"].reverse()

        # Act
        after = command.fingerprint(api, "doka-labs/Example", ENABLED)

        # Assert
        self.assertEqual(before, after)

    def test_failure_after_a_full_page_does_not_give_a_partial_fingerprint(self):
        for count, failed_page in ((100, 2), (1000, 11)):
            with self.subTest(count=count):
                # Arrange
                api = self.assets(count)
                request = api.request

                def fail_page(route, page=failed_page, fetch=request):
                    if route.endswith(f"&page={page}"):
                        raise GitHubError("Asset listing failed.")

                    return fetch(route)

                api.request = fail_page

                # Act
                with self.assertRaises(GitHubError) as raised:
                    command.fingerprint(api, "doka-labs/Example", ENABLED)

                # Assert
                self.assertEqual("Asset listing failed.", str(raised.exception))

    def test_new_release_changes_the_fingerprint(self):
        # Arrange
        before = command.fingerprint(ReleaseApi([release("v1.0.0")]), "doka-labs/Example", ENABLED)

        # Act
        after = command.fingerprint(ReleaseApi([release("v1.0.0"), release("v1.1.0", 2)]),
                                    "doka-labs/Example", ENABLED)

        # Assert
        self.assertNotEqual(before, after)

    def test_changed_asset_changes_the_fingerprint(self):
        # Arrange
        api = ReleaseApi([release("v1.0.0")])
        before = command.fingerprint(api, "doka-labs/Example", ENABLED)
        api.assets["1"] = [{"id": 5, "name": "candidate.json", "digest": "sha256:" + "a" * 64, "size": 10}]

        # Act
        after = command.fingerprint(api, "doka-labs/Example", ENABLED)

        # Assert
        self.assertNotEqual(before, after)

    def test_same_releases_give_the_same_fingerprint(self):
        # Arrange
        first = command.fingerprint(ReleaseApi([release("v1.0.0")]), "doka-labs/Example", ENABLED)

        # Act
        second = command.fingerprint(ReleaseApi([release("v1.0.0")]), "doka-labs/Example", ENABLED)

        # Assert
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
