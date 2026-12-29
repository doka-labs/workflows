import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from tools.quality_dashboard import reports
from tools.release_lines import artifacts, coordinator, qualification, report_delivery
from tools.release_lines.tests.test_evidence_binding import (
    GATES,
    REGRESSION,
    SNAPSHOT,
    TESTS,
    VERSION,
    BindingTestCase,
)

ENVIRONMENT = {"GITHUB_REPOSITORY": "doka-labs/Example", "GITHUB_RUN_ID": "42", "GITHUB_RUN_ATTEMPT": "3",
               "GITHUB_SHA": "a" * 40}
FILES = {"first.html": b"<p>first\r\n</p>", "second.html": "<p>\u00fc</p>".encode()}


def archive(files):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, data in files.items():
            bundle.writestr(name, data)

    return stream.getvalue()


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

        self.data = archive(FILES)
        digest = hashlib.sha256(self.data).hexdigest()
        self.delivery = {"artifactId": "123", "attempt": "2", "checkRunId": "87", "digest": digest,
                         "reports": [{"id": "one", "asset": "first.html"}, {"id": "two", "asset": "second.html"}]}

        self.job = {"check_run_url": "https://api.github.com/repos/doka-labs/Example/check-runs/87",
                    "run_id": 42, "head_sha": ENVIRONMENT["GITHUB_SHA"], "conclusion": "success"}
        self.artifact = {"id": 123, "name": "quality-reports-v1.2.3-2-87", "expired": False,
                         "workflow_run": {"id": 42, "head_sha": ENVIRONMENT["GITHUB_SHA"]},
                         "size_in_bytes": len(self.data), "digest": "sha256:" + digest}
        self.api = mock.Mock()
        self.api.request.return_value = self.artifact
        self.fetch = mock.Mock(return_value=self.data)

    def collect(self, jobs=None):
        delivery = report_delivery.parse(json.dumps(self.delivery))
        return report_delivery.collect(self.api, ENVIRONMENT, "1.2.3", delivery,
                                       [self.job] if jobs is None else jobs, self.root, fetch=self.fetch)

    def test_partial_rerun_uses_the_named_successful_attempt_and_exact_upload(self):
        # Arrange
        expected = {name: hashlib.sha256(data).hexdigest() for name, data in FILES.items()}

        # Act
        result = self.collect()
        reports.unpack(self.root / reports.BUNDLE, reports.bindings({"reports": result, "evidence": True}), self.root)

        # Assert
        self.api.request.assert_called_once_with("repos/doka-labs/Example/actions/artifacts/123")
        self.assertEqual(expected, {item["asset"]: item["sha256"] for item in result})
        self.assertEqual(FILES, {name: (self.root / name).read_bytes() for name in FILES})

    def test_attempt_job_listing_follows_pagination_without_latest_filter(self):
        # Arrange
        first = [{"id": number, "name": "tests"} for number in range(1, 26)]
        producer = {**self.job, "id": 26, "name": "reports"}
        self.api.request.side_effect = [{"total_count": 26, "jobs": first}, {"total_count": 26, "jobs": [producer]}]
        prefix = "repos/doka-labs/Example/actions/runs/42/attempts/2/jobs?per_page=25&page="

        # Act
        jobs = qualification.run_jobs(self.api, "doka-labs/Example", "42", attempt="2")

        # Assert
        self.assertEqual([mock.call(prefix + "1"), mock.call(prefix + "2")], self.api.request.call_args_list)
        self.assertEqual(producer, jobs[-1])

    def test_invalid_upload_identity_never_downloads(self):
        for change in ({"id": 124}, {"name": "quality-reports-v1.2.4-2-87"}, {"name": "quality-reports-v1.2.3-1-87"},
                       {"expired": True}, {"digest": "sha256:" + "0" * 64}, {"size_in_bytes": 100_000_000},
                       {"workflow_run": {"id": 43, "head_sha": "a" * 40}},
                       {"workflow_run": {"id": 42, "head_sha": "b" * 40}}):
            with self.subTest(change=change):
                # Arrange
                self.api.request.return_value = {**self.artifact, **change}

                # Act
                with self.assertRaises(reports.ReportError) as raised:
                    self.collect()

                # Assert
                self.assertIn("artifact", str(raised.exception))
                self.fetch.assert_not_called()

    def test_unproven_job_never_downloads(self):
        for jobs in ([], [self.job, self.job], [{**self.job, "conclusion": "failure"}],
                     [{**self.job, "check_run_url": "/check-runs/187"}], [{**self.job, "run_id": 43}]):
            with self.subTest(jobs=jobs):
                # Arrange
                producer = jobs

                # Act
                with self.assertRaises(reports.ReportError) as raised:
                    self.collect(producer)

                # Assert
                self.assertIn("unique successful job", str(raised.exception))
                self.fetch.assert_not_called()

    def test_future_attempt_never_downloads(self):
        # Arrange
        self.delivery["attempt"] = "4"

        # Act
        with self.assertRaises(reports.ReportError) as raised:
            self.collect()

        # Assert
        self.assertIn("attempt", str(raised.exception))
        self.fetch.assert_not_called()

    def test_changed_zip_leaves_no_handoff(self):
        # Arrange
        self.fetch.return_value = self.data + b"!"

        # Act
        with self.assertRaises(reports.ReportError) as raised:
            self.collect()

        # Assert
        self.assertIn("archive differs", str(raised.exception))
        self.assertFalse((self.root / reports.BUNDLE).exists())

    def test_empty_output_or_invalid_inventory_cannot_opt_out(self):
        item = self.delivery["reports"][0]
        for change in ({"artifactId": ""}, {"checkRunId": ""}, {"digest": ""}, {"attempt": 2}, {"reports": []},
                       {"reports": [item, {**item, "asset": "different.html"}]},
                       {"reports": [item, {**item, "id": "different"}]},
                       {"reports": [{**item, "asset": "../first.html"}]}, {"reports": [item] * 9}):
            with self.subTest(change=change):
                # Arrange
                data = json.dumps({**self.delivery, **change})

                # Act
                with self.assertRaises(reports.ReportError) as raised:
                    report_delivery.parse(data)

                # Assert
                self.assertTrue(str(raised.exception))

    def test_duplicate_archive_member_cannot_replace_the_first_document(self):
        # Arrange
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as bundle:
            bundle.writestr("first.html", FILES["first.html"])
            with self.assertWarns(UserWarning):
                bundle.writestr("first.html", b"<p>replacement</p>")

        # Act
        with self.assertRaises(reports.ReportError) as raised:
            report_delivery.read_files(stream.getvalue(), {"first.html"})

        # Assert
        self.assertIn("duplicate", str(raised.exception))

    def test_only_complete_flat_utf8_reports_are_accepted(self):
        for files in ({"first.html": b"a"}, {**FILES, "other.html": b"a"}, {**FILES, "first.html": b" "},
                      {**FILES, "first.html": b"\xff"}, {**FILES, "../escape": b"x"},
                      {**FILES, "first.html": b"a" * (reports.MAX_BYTES + 1)}):
            with self.subTest(names=sorted(files)):
                # Arrange
                data = archive(files)

                # Act
                with self.assertRaises(reports.ReportError) as raised:
                    report_delivery.read_files(data, set(FILES))

                # Assert
                self.assertIn("report", str(raised.exception))


class QualificationReportTests(BindingTestCase):
    def test_qualification_binds_the_uploaded_documents_before_signing(self):
        # Arrange
        data = archive(FILES)
        digest = hashlib.sha256(data).hexdigest()
        producer = {"artifactId": "123", "attempt": "1", "checkRunId": "87", "digest": digest}
        declared = [{"id": "one", "asset": "first.html"}, {"id": "two", "asset": "second.html"}]
        environment = {**self.environment, "GITHUB_REF": "refs/heads/main",
                       "QUALITY_REPORTS": json.dumps({**producer, "reports": declared})}
        output = self.reports / "qualification"
        path = self.evidence_file()

        policy = {"release": {"packages": ["Doka.Core"]}, "qualification": {"gates": [], "testResults": {"skips": []}}}
        origin = {"head_sha": environment["GITHUB_SHA"], "id": 100001}
        api = mock.Mock()
        api.request.side_effect = [
            {"total_count": 1, "jobs": [
                {"id": 1, "name": "reports", "run_id": 100001, "head_sha": environment["GITHUB_SHA"],
                 "check_run_url": "https://api.github.com/repos/doka-labs/Example/check-runs/87",
                 "conclusion": "success"}]},
            {"id": 123, "workflow_run": origin, "expired": False, "name": f"quality-reports-v{VERSION}-1-87",
             "digest": "sha256:" + digest, "size_in_bytes": len(data)},
        ]

        with mock.patch.object(coordinator, "observe_authority", return_value={"policy": policy, "commit": "a" * 40}), \
                mock.patch.object(qualification.policies, "freeze_line", return_value=SNAPSHOT), \
                mock.patch.object(qualification, "protected_gates", return_value=list(GATES)), \
                mock.patch.object(qualification, "check_tests", return_value=TESTS), \
                mock.patch.object(qualification, "test_projects", return_value={}), \
                mock.patch.object(qualification, "require_package_validation", return_value=[]), \
                mock.patch.object(qualification, "check_regression", return_value=REGRESSION), \
                mock.patch.object(artifacts.GitHub, "request", return_value=data) as transport:

            # Act
            result = qualification.qualify(api, environment, self.root, version=VERSION, qualification_only=False,
                                           trx_dir=self.reports, output=output, package_dir=self.reports,
                                           coverage_path=path)

        # Assert
        transport.assert_called_once_with("repos/doka-labs/Example/actions/artifacts/123/zip", binary=True, timeout=600)
        predicate = json.loads((output / "qualification.json").read_bytes())
        self.assertTrue(result["evidence"])
        self.assertEqual(producer, predicate["reportProducer"])
        self.assertEqual([{**item, "sha256": hashlib.sha256(FILES[item["asset"]]).hexdigest()} for item in declared],
                         predicate["reports"])
        self.assertTrue((output / "evidence" / reports.BUNDLE).is_file())
