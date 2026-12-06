import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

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

    def test_badges_show_the_documentation_release(self):
        # Arrange
        self.write()

        # Act
        badge = (self.stage / "quality" / "badges" / "line-coverage.svg").read_text(encoding="utf-8")

        # Assert
        self.assertIn("<title>line coverage of v1.1.0: 79.41%</title>", badge)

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
        text = site.badge("line coverage", "<b>&", "#000", 'a "title"')

        # Act
        risky = [word for word in ("<script", "href", "<b>", "@import", "url(") if word in text]

        # Assert
        self.assertEqual([], risky)


class VendorTests(unittest.TestCase):
    def test_vendored_chart_library_is_the_reviewed_file(self):
        # Arrange
        vendor = site.ASSETS / "vendor"
        lock = json.loads((vendor / "echarts.lock.json").read_text(encoding="utf-8"))

        # Act
        digests = {name: hashlib.sha256((vendor / name).read_bytes()).hexdigest() for name in lock["files"]}

        # Assert
        self.assertEqual({name: entry["sha256"] for name, entry in lock["files"].items()}, digests)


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


class ReleaseApi:
    def __init__(self, releases, settings=None):
        self.releases, self.settings, self.assets, self.routes = releases, settings, {}, []

    def request(self, route, *arguments, **options):
        self.routes.append(route)
        if "/contents/" in route:
            if self.settings is None:
                raise GitHubError("GitHub request returned an unsuccessful HTTP status.", code="github_http_error",
                                  http_status=404)

            return {"content": base64.b64encode(json.dumps(self.settings).encode("utf-8")).decode("ascii")}

        if "/assets" in route:
            return self.assets.get(route.split("/releases/")[1].split("/")[0], [])

        return self.releases if route.endswith("page=1") else []


def release(tag, identity=1, prerelease=False):
    return {"id": identity, "tag_name": tag, "draft": False, "immutable": True, "prerelease": prerelease,
            "published_at": "2026-12-01T00:00:00Z"}


ENABLED = {"schemaVersion": 1, "enabled": True, "includePrereleases": True, "publishSourceText": False}


MANIFEST = {"repository": "doka-labs/Example", "tag": "v2.0.0", "version": "2.0.0", "commit": "c" * 40,
            "tree": "e" * 40, "sourceRef": "refs/heads/main"}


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
        self.assertEqual({"schemaVersion": 1, "enabled": False, "includePrereleases": False,
                          "publishSourceText": False}, settings)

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
        from unittest import mock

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
    def plan(self, api, tag, owner=None):
        owner = owner or Owner()
        api.assets["2"] = [{"id": 5, "name": "candidate.json", "size": 1}]
        return command.plan(api, "doka-labs/Example", tag, "Release", verify=owner.verify, download=owner.download)

    def test_highest_stable_release_builds_only_itself(self):
        # Arrange
        api = ReleaseApi([release("v1.0.0"), release("v1.1.0", 2)], ENABLED)

        # Act
        builds = self.plan(api, "v1.1.0")

        # Assert
        self.assertEqual([{"tag": "v1.1.0", "configuration": "Release", "role": "released"}], builds)

    def test_maintenance_release_also_builds_the_owner_in_the_owners_recorded_configuration(self):
        # Arrange
        api = ReleaseApi([release("v1.0.1"), release("v2.0.0", 2)], ENABLED)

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


class FingerprintTests(unittest.TestCase):
    def test_new_release_changes_the_fingerprint(self):
        # Arrange
        before = command.fingerprint(ReleaseApi([release("v1.0.0")]), "doka-labs/Example")

        # Act
        after = command.fingerprint(ReleaseApi([release("v1.0.0"), release("v1.1.0", 2)]), "doka-labs/Example")

        # Assert
        self.assertNotEqual(before, after)

    def test_changed_asset_changes_the_fingerprint(self):
        # Arrange
        api = ReleaseApi([release("v1.0.0")])
        before = command.fingerprint(api, "doka-labs/Example")
        api.assets["1"] = [{"name": "candidate.json", "digest": "sha256:" + "a" * 64, "size": 10}]

        # Act
        after = command.fingerprint(api, "doka-labs/Example")

        # Assert
        self.assertNotEqual(before, after)

    def test_same_releases_give_the_same_fingerprint(self):
        # Arrange
        first = command.fingerprint(ReleaseApi([release("v1.0.0")]), "doka-labs/Example")

        # Act
        second = command.fingerprint(ReleaseApi([release("v1.0.0")]), "doka-labs/Example")

        # Assert
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
