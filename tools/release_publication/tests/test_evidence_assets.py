import hashlib
import json
from unittest import mock

from tools.coverage.tests.test_coverage import NOW
from tools.quality_dashboard import reports
from tools.release_lines import qualification
from tools.release_lines.tests.test_evidence_binding import (
    GATES,
    REGRESSION,
    SNAPSHOT,
    TESTS,
    VERSION,
    BindingTestCase,
)
from tools.release_publication import publication


class EvidenceAssetTestCase(BindingTestCase):
    def setUp(self):
        super().setUp()
        path = self.evidence_file()
        document, digest = self.read(path)
        self.bound = qualification.write_evidence(self.reports / "qualification", path, document, digest,
                                                  self.environment, snapshot=SNAPSHOT, gates=GATES, tests=TESTS,
                                                  regression=REGRESSION, now=NOW)
        self.directory = self.reports / "qualification" / "evidence"
        self.qualification = {"evidence": dict(self.bound)}
        self.manifest = {"schemaVersion": 1, "repository": "doka-labs/Example", "version": VERSION,
                         "tag": f"v{VERSION}", "sourceRef": "refs/heads/main",
                         "commit": self.environment["GITHUB_SHA"], "tree": self.tree, "packages": [], "symbols": [],
                         "sboms": {}, "notesSha256": "1" * 64, "probesSha256": "2" * 64,
                         "evidence": dict(self.bound)}

    def failure(self, manifest=None, bound=None, directory=None):
        with self.assertRaises(publication.PublicationError) as raised:
            publication.require_evidence(manifest or self.manifest, bound or self.qualification,
                                         directory or self.directory)

        return str(raised.exception)


class BoundEvidenceTests(EvidenceAssetTestCase):
    def test_qualification_without_the_field_binds_no_evidence(self):
        # Arrange
        earlier = {"packageValidation": []}

        # Act
        bound = publication.bound_evidence(earlier)

        # Assert
        self.assertEqual({}, bound)

    def test_qualification_names_both_files_with_their_digests(self):
        # Arrange
        attested = self.qualification

        # Act
        bound = publication.bound_evidence(attested)

        # Assert
        self.assertEqual(self.bound, bound)

    def test_qualification_naming_another_file_fails(self):
        # Arrange
        attested = {"evidence": {**self.bound, "extra.json": "3" * 64}}

        # Act
        with self.assertRaises(publication.PublicationError) as raised:
            publication.bound_evidence(attested)

        # Assert
        self.assertIn("names its evidence files in an unknown form", str(raised.exception))


class ExpectedAssetTests(EvidenceAssetTestCase):
    def test_evidence_files_are_assets_of_the_candidate(self):
        # Arrange
        manifest = self.manifest

        # Act
        assets = publication.expected_assets(manifest)

        # Assert
        self.assertEqual({"release-notes.md": "1" * 64, "symbol-probes.json": "2" * 64, **self.bound}, assets)

    def test_manifest_without_the_field_has_the_assets_of_earlier_versions(self):
        # Arrange
        del self.manifest["evidence"]

        # Act
        assets = publication.expected_assets(self.manifest)

        # Assert
        self.assertEqual({"release-notes.md": "1" * 64, "symbol-probes.json": "2" * 64}, assets)

    def test_manifest_naming_another_file_as_evidence_fails(self):
        # Arrange
        self.manifest["evidence"] = {"readme.txt": "3" * 64}

        # Act
        with self.assertRaises(publication.PublicationError) as raised:
            publication.expected_assets(self.manifest)

        # Assert
        self.assertIn("names its evidence files in an unknown form", str(raised.exception))


class RequireEvidenceTests(EvidenceAssetTestCase):
    def test_qualified_evidence_of_this_candidate_passes(self):
        # Arrange
        manifest = self.manifest

        # Act
        result = publication.require_evidence(manifest, self.qualification, self.directory)

        # Assert
        self.assertIsNone(result)

    def test_candidate_and_qualification_without_evidence_pass(self):
        # Arrange
        del self.manifest["evidence"]

        # Act
        result = publication.require_evidence(self.manifest, {}, self.directory)

        # Assert
        self.assertIsNone(result)

    def test_candidate_without_the_evidence_its_qualification_attested_fails(self):
        # Arrange
        del self.manifest["evidence"]

        # Act
        message = self.failure()

        # Assert
        self.assertIn("differ from the ones its qualification attested", message)

    def test_candidate_with_evidence_its_qualification_did_not_attest_fails(self):
        # Arrange
        earlier = {"packageValidation": []}

        # Act
        message = self.failure(bound=earlier)

        # Assert
        self.assertIn("differ from the ones its qualification attested", message)

    def test_evidence_file_with_other_bytes_fails(self):
        # Arrange
        path = self.directory / "quality-evidence.json"
        path.write_bytes(path.read_bytes().replace(b'"passed":9', b'"passed":8'))

        # Act
        message = self.failure()

        # Assert
        self.assertEqual("quality-evidence.json differs from the qualified evidence.", message)

    def test_evidence_of_another_version_fails(self):
        # Arrange
        self.manifest["version"] = "1.4.0"

        # Act
        message = self.failure()

        # Assert
        self.assertEqual("The evidence belongs to another candidate.", message)

    def test_evidence_of_another_line_fails(self):
        # Arrange
        self.manifest["sourceRef"] = "refs/heads/maintenance/1.x"

        # Act
        message = self.failure()

        # Assert
        self.assertEqual("The quality evidence does not belong to this publishable candidate.", message)


class HandoffTests(EvidenceAssetTestCase):
    def assemble(self, manifest):
        handoff = self.reports / "handoff"
        (handoff / "candidate").mkdir(parents=True)
        for name, text in (("release-notes.md", "notes\n"), ("symbol-probes.json", "{}\n")):
            (handoff / "candidate" / name).write_text(text, encoding="utf-8")
            manifest["notesSha256" if name.endswith(".md") else "probesSha256"] = hashlib.sha256(
                text.encode("utf-8")).hexdigest()

        (handoff / "candidate" / "candidate.json").write_text(json.dumps(manifest), encoding="utf-8")
        publication.write_evidence_handoff(manifest, self.directory, handoff / "evidence-handoff" / "evidence.json")
        output = self.reports / "assembled"
        return handoff, output, publication.assemble_candidate(handoff, self.reports, output)

    def test_stage_job_rebuilds_the_evidence_files_byte_for_byte(self):
        # Arrange
        manifest = self.manifest

        # Act
        _, output, names = self.assemble(manifest)

        # Assert
        self.assertEqual((["candidate.json", "coverage-evidence.json", "quality-evidence.json", "release-notes.md",
                           "symbol-probes.json"],
                          (self.directory / "coverage-evidence.json").read_bytes()),
                         (names, (output / "coverage-evidence.json").read_bytes()))

    def test_evidence_handoff_rejects_boolean_schema_version_before_copying_evidence(self):
        # Arrange
        handoff, _, _ = self.assemble(self.manifest)
        path = handoff / "evidence-handoff" / "evidence.json"
        document = json.loads(path.read_text(encoding="ascii"))
        document["schemaVersion"] = True
        path.write_text(json.dumps(document), encoding="ascii")
        output = self.reports / "retry"

        # Act
        with self.assertRaises(publication.PublicationError) as raised:
            publication.assemble_candidate(handoff, self.reports, output)

        # Assert
        self.assertIn("schemaVersion", str(raised.exception))
        self.assertFalse((output / "coverage-evidence.json").exists())

    def test_candidate_without_evidence_writes_an_empty_handoff(self):
        # Arrange
        del self.manifest["evidence"]

        # Act
        handoff, _, names = self.assemble(self.manifest)

        # Assert
        self.assertEqual(({"schemaVersion": 1, "files": {}}, ["candidate.json", "release-notes.md",
                                                               "symbol-probes.json"]),
                         (json.loads((handoff / "evidence-handoff" / "evidence.json").read_text()), names))

    def test_handoff_with_other_evidence_than_the_manifest_fails(self):
        # Arrange
        self.manifest["evidence"]["quality-evidence.json"] = "9" * 64

        # Act
        with self.assertRaises(publication.PublicationError) as raised:
            self.assemble(self.manifest)

        # Assert
        self.assertEqual("The handoff does not hold the attested candidate: quality-evidence.json.",
                         str(raised.exception))


class InvalidEvidenceTests(EvidenceAssetTestCase):
    def test_invalid_evidence_bytes_with_matching_digests_fail_as_a_publication_error(self):
        # Arrange
        path = self.directory / "quality-evidence.json"
        path.write_bytes(b"{}\n")
        self.bound["quality-evidence.json"] = hashlib.sha256(b"{}\n").hexdigest()
        self.manifest["evidence"] = dict(self.bound)

        # Act
        message = self.failure(bound={"evidence": dict(self.bound)})

        # Assert
        self.assertIn("The evidence of the candidate is invalid", message)


class ReportPublicationTests(EvidenceAssetTestCase):
    def setUp(self):
        super().setUp()
        self.content = b"<p>\xc3\xbc\r\n</p>"
        self.item = {"asset": "one.html", "id": "first", "sha256": hashlib.sha256(self.content).hexdigest()}
        self.manifest["reports"] = [self.item]
        self.qualification["reports"] = [self.item]

    def test_candidate_restores_only_the_qualified_bytes_and_stage_retries_without_the_upload(self):
        # Arrange
        packages = self.reports / "packages"
        packages.mkdir()
        handoff = self.reports / "handoff"
        candidate = handoff / "candidate"
        environment = {**self.environment, "GITHUB_REF": self.manifest["sourceRef"]}
        probes = self.reports / "probes.json"
        probes.write_bytes(b"{}")
        bundle = self.directory / reports.BUNDLE
        bundle.write_text(json.dumps({"one.html": reports.encode(self.content)}), encoding="ascii")

        # WHY: Run both handoffs and a retry in order. Only the unrelated
        # package, policy and attestation lookups are replaced in this test.
        with mock.patch.object(publication, "observe_authority", return_value={"policy": {}}), \
                mock.patch.object(publication, "require_release_workflow"), \
                mock.patch.object(publication.policies, "select_line"), \
                mock.patch.object(publication, "check_packages", return_value=([], [])), \
                mock.patch.object(publication.nuget, "availability", return_value=[]), \
                mock.patch.object(publication, "require_validated_archives"), \
                mock.patch.object(publication, "run_qualification", return_value=self.qualification), \
                mock.patch.object(publication, "release_notes", return_value="notes"):
            # Act
            manifest = publication.candidate(None, environment, self.root, version=VERSION, directory=packages,
                                             probes=probes, output=candidate, evidence=self.directory)
            publication.write_evidence_handoff(manifest, candidate, handoff / "evidence-handoff" / "evidence.json")
            bundle.unlink()
            first = self.reports / "first"
            retry = self.reports / "retry"
            publication.assemble_candidate(handoff, packages, first)
            names = publication.assemble_candidate(handoff, packages, retry)

        # Assert
        self.assertEqual(self.qualification["reports"], manifest["reports"])
        self.assertIn("one.html", names)
        self.assertEqual(self.content, (retry / "one.html").read_bytes())
        self.assertEqual({name: (first / name).read_bytes() for name in names},
                         {name: (retry / name).read_bytes() for name in names})

    def test_stage_resumes_without_overwriting_an_uploaded_report(self):
        # Arrange
        (self.directory / "one.html").write_bytes(self.content)
        (self.directory / publication.NOTES).write_bytes(b"notes")
        (self.directory / publication.PROBES).write_bytes(b"{}")
        self.manifest.update(notesSha256=hashlib.sha256(b"notes").hexdigest(),
                             probesSha256=hashlib.sha256(b"{}").hexdigest())
        (self.directory / publication.CANDIDATE).write_text(json.dumps(self.manifest), encoding="ascii")

        tag = self.manifest["tag"]
        release = {"id": 8, "draft": True, "name": tag, "tag_name": tag, "body": "notes", "prerelease": True}
        asset = {"id": 9, "name": "one.html", "state": "uploaded", "digest": "sha256:" + self.item["sha256"]}
        api = mock.Mock()
        api.request.side_effect = [[release], [asset]]

        # Act
        with mock.patch.object(publication, "run") as upload:
            result = publication.stage(api, self.manifest["repository"], self.directory)

        # Assert
        self.assertNotIn("one.html", result["uploaded"])
        self.assertEqual(publication.CANDIDATE, result["uploaded"][-1])
        self.assertFalse(any("one.html" in str(call) for call in upload.call_args_list))

    def test_report_handoff_rejects_a_changed_byte_before_writing(self):
        # Arrange
        path = self.directory / reports.BUNDLE
        changed = reports.encode(self.content[:-1] + b"!")
        path.write_text(json.dumps({"one.html": changed}), encoding="ascii")

        # Act
        with self.assertRaises(reports.ReportError) as raised:
            reports.unpack(path, publication.bound_reports(self.manifest), self.directory)

        # Assert
        self.assertIn("one.html differs", str(raised.exception))
        self.assertFalse((self.directory / "one.html").exists())

    def test_id_substitution_with_the_same_digest_fails(self):
        # Arrange
        self.manifest["reports"] = [{**self.item, "id": "other"}]

        # Act
        message = self.failure()

        # Assert
        self.assertIn("differ from the qualified reports", message)

    def test_report_cannot_replace_an_existing_asset(self):
        # Arrange
        self.manifest["sboms"]["one.html"] = {"sha256": "0" * 64}

        # Act
        with self.assertRaises(publication.PublicationError) as raised:
            publication.expected_assets(self.manifest)

        # Assert
        self.assertIn("collides", str(raised.exception))

    def test_conflicting_qualifications_fail_in_either_order(self):
        predicate = {"commit": self.manifest["commit"], "version": VERSION, "snapshot": {"qualificationOnly": False}}
        rows = [{"runId": 10, "attempt": 2, "predicate": item}
                for item in (predicate, {**predicate, **self.qualification})]

        for order in (rows, rows[::-1]):
            with self.subTest(first_has_reports="reports" in order[0]["predicate"]):
                # Arrange
                verify = mock.Mock(return_value=order)

                # Act
                with self.assertRaises(publication.PublicationError) as raised:
                    publication.run_qualification(self.manifest, 10, 2, verify=verify)

                # Assert
                self.assertIn("Conflicting report bindings", str(raised.exception))
