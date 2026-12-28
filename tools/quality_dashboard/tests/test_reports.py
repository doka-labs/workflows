import hashlib
import json
from unittest import mock

from tools.quality_dashboard import __main__ as command
from tools.quality_dashboard import catalog, config, fixture, projection, site
from tools.quality_dashboard.tests.test_catalog import REPOSITORY, CatalogTestCase
from tools.quality_dashboard.tests.test_config import settings
from tools.quality_dashboard.tests.test_site import ReleaseApi, StageTestCase
from tools.release_lines import attestation
from tools.release_lines.tests.test_evidence_binding import TESTS, VERSION

FIRST = {"id": "first", "asset": "one.html", "title": 'One & "<script>"'}
SECOND = {"id": "second", "asset": "two.html", "title": "Two"}
DOCUMENT = b'<script>document.title = "original"</script>'


def binding(item, data=DOCUMENT):
    return {"id": item["id"], "asset": item["asset"], "sha256": hashlib.sha256(data).hexdigest()}


class CatalogReportTests(CatalogTestCase):
    def setUp(self):
        super().setUp()
        self.manifest["reports"] = [binding(FIRST)]
        result = {**TESTS[0]["trx"][0], "run": "test-results-unit", "passed": 9, "skipped": 1}
        self.qualification.update(commit=self.manifest["commit"], version=VERSION, reports=[binding(FIRST)],
                                  snapshot={"qualificationOnly": False}, tests=[{**TESTS[0], "trx": [result]}])
        self.artifact = mock.Mock(side_effect=AssertionError("Unexpected Actions artifact download"))

    def verify(self, subject, repository, predicate_type, **options):
        predicate = self.qualification if predicate_type == attestation.RELEASE_QUALIFICATION else {}
        return [{"runId": 100001, "attempt": 2, "predicate": predicate}]

    def read_reports(self):
        return catalog.build(self.fake, REPOSITORY, verify=self.verify, download=self.fake.download,
                             artifact=self.artifact, documentation_tag=f"v{VERSION}")

    def test_owner_rebuild_needs_only_release_assets_and_attestations(self):
        # Arrange
        self.fake.add(f"v{VERSION}", {**self.files(), "one.html": DOCUMENT})

        # Act
        entries = self.read_reports()

        # Assert
        self.assertEqual({"one.html": DOCUMENT}, entries[0]["evidence"]["reports"])
        self.artifact.assert_not_called()

    def test_coverage_baseline_does_not_depend_on_html(self):
        # Arrange
        self.fake.add(f"v{VERSION}", self.files())

        # Act
        baseline = catalog.find_baseline(self.fake, REPOSITORY, "1.5.0", "refs/heads/main",
                                         verify=self.verify, download=self.fake.download)

        # Assert
        self.assertEqual(f"v{VERSION}", baseline["tag"])

    def test_missing_or_changed_promised_file_blocks_pages(self):
        for extra in ({}, {"one.html": DOCUMENT[:-1] + b"!"}):
            with self.subTest(extra=extra):
                # Arrange
                self.fake.releases.clear()
                self.fake.add(f"v{VERSION}", {**self.files(), **extra})

                # Act
                with self.assertRaises(catalog.CatalogError) as raised:
                    self.read_reports()

                # Assert
                self.assertIn("one.html", str(raised.exception))

    def test_mixed_pins_cannot_silently_drop_a_qualified_report(self):
        # Arrange
        del self.manifest["reports"]
        self.fake.add(f"v{VERSION}", self.files())

        # Act
        with self.assertRaises(catalog.CatalogError) as raised:
            self.read_reports()

        # Assert
        self.assertIn("differ from the qualified reports", str(raised.exception))


class ReportPageTests(StageTestCase):
    def setUp(self):
        super().setUp()
        self.entries = fixture.releases()
        self.settings = {**settings(), "reports": [FIRST, SECOND]}

    def supply(self, index, item, data):
        evidence = self.entries[index]["evidence"]
        evidence["manifest"]["commit"] = evidence["coverage"]["identity"]["commit"]
        evidence["manifest"].setdefault("reports", []).append(binding(item, data))
        evidence.setdefault("reports", {})[item["asset"]] = data

    def write(self, tag="v1.1.0"):
        result = self.project(self.entries, self.settings, tag)
        site.write(self.stage, result)

        return result

    def test_optional_selection_keeps_schema_one_and_rejects_bad_names(self):
        for update in ({"id": "../a"}, {"asset": "a/b.html"}, {"title": "a\nb"}, {"title": ""},
                       {"asset": "two.html"}, {"id": "second"}, {"title": "two"}, {"extra": True}):
            with self.subTest(update=update):
                # Arrange
                data = json.dumps({**settings(), "reports": [{**FIRST, **update}, SECOND]})

                # Act
                with self.assertRaises(config.ConfigError) as raised:
                    config.parse(data)

                # Assert
                self.assertIn("report", str(raised.exception))

    def test_disabled_dashboard_cannot_select_public_documents(self):
        # Arrange
        data = json.dumps({**settings(enabled=False, prereleases=False), "reports": [FIRST]})

        # Act
        with self.assertRaises(config.ConfigError) as raised:
            config.parse(data)

        # Assert
        self.assertIn("not enabled", str(raised.exception))

    def test_schema_one_without_selection_never_copies_report_bytes(self):
        # Arrange
        self.settings = settings()
        self.supply(3, FIRST, DOCUMENT)

        # Act
        result = self.write()

        # Assert
        self.assertNotIn("reports", result)
        self.assertFalse((self.stage / "quality/reports").exists())
        self.assertNotIn("Reports", (self.stage / "quality/toc.yml").read_text())

    def test_two_wrappers_preserve_titles_and_isolate_documents(self):
        # Arrange
        self.settings = config.parse(json.dumps(self.settings))
        self.supply(-1, SECOND, b"Only second")
        self.supply(-1, FIRST, DOCUMENT)
        root = self.stage / "quality"

        # Act
        result = self.write()

        # Assert
        self.assertEqual(["first", "second"], [item["id"] for item in result["reports"]])
        self.assertIn("href: reports.md", (root / "toc.yml").read_text())
        self.assertIn('href="reports/first/index.html">One &amp; &quot;&lt;script&gt;', (root / "reports.md").read_text())
        self.assertEqual(["first/index.html", "second/index.html"],
                         sorted(str(p.relative_to(root / "reports")) for p in (root / "reports").rglob("*.*")))

        first = (root / "reports/first/index.html").read_text()
        self.assertIn('sandbox="allow-scripts"', first)
        self.assertNotIn("allow-same-origin", first)
        self.assertNotIn("const hosts", first)
        self.assertIn("default-src 'none'", first)
        self.assertIn("&lt;script&gt;document.title", first)
        self.assertNotIn(DOCUMENT.decode(), first)
        self.assertNotIn("Only second", first)
        self.assertIn("Only second", (root / "reports/second/index.html").read_text())
        self.assertIn("Release v1.1.0", first)
        self.assertIn("c" * 40, first)

    def test_default_branch_link_hosts_reach_the_page_but_never_the_sandbox(self):
        # Arrange
        api = ReleaseApi([], {**self.settings, "reportLinkHosts": ["github.com", "a.example"]})
        self.supply(-1, FIRST, DOCUMENT)

        # Act
        self.settings = command.repository_settings(api, REPOSITORY)
        result = self.write()

        # Assert
        self.assertEqual([f"repos/{REPOSITORY}/contents/{config.CONFIG_PATH}"], api.routes)
        page = (self.stage / "quality/reports/first/index.html").read_text()
        self.assertIn('</iframe>\n<script>\nconst hosts = ["github.com", "a.example"];\n', page)
        self.assertEqual(1, page.count('sandbox="'))
        self.assertIn('sandbox="allow-scripts"', page)
        self.assertIn("frame-src 'self'", page)
        self.assertEqual(hashlib.sha256(page.encode()).hexdigest(), result["reports"][0]["sha256"])

    def test_documentation_tag_alone_selects_the_report(self):
        for index in (1, 2, 3):
            with self.subTest(index=index):
                # Arrange
                self.entries = fixture.releases()
                self.settings["includePrereleases"] = False
                for position in (1, 2, 3):
                    self.supply(position, FIRST, f"content-{position}".encode())

                tag = self.entries[index]["tag"]

                # Act
                self.project(self.entries, self.settings, tag)

                # Assert
                text = (self.stage / "quality/reports/first/index.html").read_text()
                self.assertIn(f"content-{index}", text)
                self.assertIn(f"Release {tag}", text)

    def test_no_fallback_to_another_release_or_another_asset(self):
        # Arrange
        self.supply(2, FIRST, DOCUMENT)
        self.supply(3, {**FIRST, "asset": "renamed.html"}, DOCUMENT)

        # Act
        result = self.write()

        # Assert
        self.assertNotIn("reports", result)
        self.assertNotIn("Reports", (self.stage / "quality/toc.yml").read_text())
        self.assertFalse((self.stage / "quality/reports").exists())

    def test_site_verification_rejects_changed_wrapper_or_unprotected_copy(self):
        for name in ("first/index.html", "raw.html"):
            with self.subTest(name=name):
                # Arrange
                self.entries = fixture.releases()
                self.supply(3, FIRST, DOCUMENT)
                self.write()
                (self.stage / "quality/reports" / name).write_bytes(DOCUMENT)

                # Act
                with self.assertRaises(projection.ProjectionError) as raised:
                    command.verify_site(self.stage)

                # Assert
                self.assertIn("report pages", str(raised.exception))
