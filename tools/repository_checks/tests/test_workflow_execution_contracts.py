import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github" / "workflows"
STEP_BLOCK = re.compile(r"^(?P<indent> {2}| {4})steps:[ \t]*\n"
                        r"(?P<body>(?:(?:^(?P=indent)  .*|^[ \t]*)\n)*)", re.MULTILINE)


def steps(path):
    workflow = path.read_text(encoding="utf-8")
    return [step for block in STEP_BLOCK.finditer(workflow)
            for step in re.split(rf"^{block['indent']}  - ", block["body"], flags=re.MULTILINE)[1:]]


def command_step(parts, command):
    return next(part for part in parts if command in part)


def caller_example(document, name):
    return document.split(f"```yaml\nname: {name}\n", 1)[1].split("```", 1)[0]


class WorkflowExecutionContractTests(unittest.TestCase):
    def test_both_product_callers_defer_drafts_and_restart_on_ready(self):
        # WHY: Skipping a job can satisfy a required check. Both callers must subscribe to
        # ready without a push and guard the call before the reusable job gets its name.
        # https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks
        # https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request
        # Arrange
        docs = ROOT / "docs" / "workflows"
        events = "types: [opened, reopened, synchronize, ready_for_review, converted_to_draft]"
        review_group = "${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}"

        # Act
        pull = (docs / "pull-requests.md").read_text(encoding="utf-8")
        checks = (docs / "repository-checks.md").read_text(encoding="utf-8")
        ci = caller_example(pull, "CI")
        review = caller_example(checks, "Dependency Review")
        reduced = pull.split("## Reduced checks", 1)[1].split("```yaml\n", 1)[1].split("```", 1)[0]

        # Assert
        for caller in (ci, review):
            self.assertIn(f"on:\n  pull_request:\n    {events}\n", caller)

        self.assertIn(f"concurrency:\n  group: {review_group}\n  cancel-in-progress: true\n", review)
        self.assertIn("    if: github.event.pull_request.draft != true\n"
                      "    uses: doka-labs/workflows/.github/workflows/dependency-review.yml@", review)
        self.assertIn("    if: &run-ci ${{ !cancelled() && github.event.pull_request.draft != true }}\n"
                      "    uses: doka-labs/workflows/.github/workflows/change-scope.yml@", ci)

        for job in ("decision-records", "architecture-document"):
            self.assertIn(f"  {job}:\n    if: *run-ci\n", ci)

        # WHY: A skipped scope protects downstream jobs only while they depend on it.
        # An always() override could start even the advisory conformance run in a draft.
        # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idneeds
        for job, needs in (("style", "scope"), ("build", "scope"), ("packages", "[scope, build]")):
            self.assertIn(f"  {job}:\n    needs: {needs}\n    if: needs.scope.outputs.scope == 'full'\n", ci)

        for job in ("python", "conformance"):
            self.assertIn(f"  {job}:\n    needs: scope\n"
                          "    if: needs.scope.outputs.scope == 'reduced' || needs.scope.outputs.scope == 'full'\n",
                          reduced)

        # WHY: A plain draft comparison leaves implicit success() in place after a failed dependency.
        # https://docs.github.com/en/actions/reference/workflows-and-actions/expressions#status-check-functions
        for example, extra in ((ci, ""), (reduced, ", python")):
            self.assertIn("  required:\n    needs: [scope, decision-records, architecture-document, "
                          f"style, build, packages{extra}]\n    if: *run-ci\n", example)

        self.assertIn("  attest:\n    needs: required\n", ci)
        self.assertIn("    if: ${{ !cancelled() && github.event_name == 'pull_request' "
                      "&& needs.required.result == 'success' }}\n", ci)

    def test_ci_shares_a_concurrency_group_only_across_runs_of_the_same_pull_request(self):
        # WHY: Two pushes to main share a ref. Even with cancellation disabled, a third
        # push can replace the pending run. Only PR transitions need a shared group.
        # https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency
        # https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#github-context
        # Arrange
        path = ROOT / "docs" / "workflows" / "pull-requests.md"
        group = "${{ github.workflow }}-${{ github.event_name == 'pull_request' && github.ref || github.run_id }}"

        # Act
        ci = caller_example(path.read_text(encoding="utf-8"), "CI")

        # Assert
        self.assertIn("  push:\n    branches:\n      - main\n", ci)
        self.assertIn(f"concurrency:\n  group: {group}\n  cancel-in-progress: true\n", ci)

    def test_reusable_required_checks_have_no_job_condition(self):
        # WHY: Skipping inside a called workflow can satisfy the full required name.
        # The caller owns the draft condition. Step conditions do not skip the job.
        # https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/troubleshooting-rules
        # https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks
        for workflow, job, name in (("required-gate", "required", "Required"),
                                    ("dependency-review", "review", "Review")):
            with self.subTest(workflow=workflow):
                # Arrange
                path = WORKFLOWS / f"{workflow}.yml"

                # Act
                jobs = path.read_text(encoding="utf-8").split("\njobs:\n", 1)[1]
                body = re.split(r"^  \S", jobs.split(f"  {job}:\n", 1)[1], maxsplit=1, flags=re.MULTILINE)[0]

                # Assert
                self.assertIn(f"    name: {name}\n", body)
                self.assertNotRegex(body, r"""(?m)^    ['"]?if['"]?\s*:""")

    def test_all_run_downloads_use_the_same_retry_at_the_workflow_commit(self):
        # Arrange
        # WHY: In a reusable workflow $/ resolves against the called repository at its SHA.
        # A local ./ action could come from a different checkout in the caller's workspace.
        # https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idstepsuses
        expected = {"self-check.yml": ["download-check"], "coverage-gate.yml": ["coverage"],
                    "package-check.yml": ["packages"],
                    "release-qualification.yml": ["packages", "coverage-evidence"],
                    "release-candidate.yml": ["packages", "evidence", "packages", "handoff", "packages", "handoff"]}

        for workflow, targets in expected.items():
            with self.subTest(workflow=workflow):
                # Act
                parts = steps(WORKFLOWS / workflow)
                downloads = [part for part in parts if "uses: $/.github/actions/download-artifact" in part]

                # Assert
                self.assertEqual(len(targets), len(downloads))
                for part, target in zip(downloads, targets, strict=True):
                    self.assertIn("        uses: $/.github/actions/download-artifact", part.splitlines())
                    self.assertIn("          path: ${{ runner.temp }}/" + target, part.splitlines())
                    self.assertNotIn("continue-on-error:", part)

                if workflow == "coverage-gate.yml":
                    self.assertIn("pattern: ${{ inputs.reports-pattern }}", downloads[0])
                    gate = command_step(parts, "python3 -E -s -m tools.coverage")
                    self.assertLess(parts.index(downloads[0]), parts.index(gate))
                    self.assertIn('tools.coverage --reports "$RUNNER_TEMP/coverage"', gate)
                    self.assertNotIn("\n        if:", gate)
                    self.assertNotIn("continue-on-error:", gate)

    def test_only_the_first_download_can_fail_without_stopping_the_handoff(self):
        # Arrange
        action = ROOT / ".github" / "actions" / "download-artifact" / "action.yml"

        # WHY: After continue-on-error, conclusion is success even when outcome is failure.
        # The default success() must stop the handoff if the retry fails.
        # https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#steps-context
        # https://docs.github.com/en/actions/reference/workflows-and-actions/expressions#status-check-functions

        # Act
        parts = steps(action)
        first, retry = [part for part in parts if "uses: actions/download-artifact@" in part]
        handoff = command_step(parts, "mv --")

        # Assert
        self.assertLess(parts.index(retry), parts.index(handoff))
        self.assertIn("      id: download", first.splitlines())
        self.assertIn("      continue-on-error: true", first.splitlines())
        self.assertNotIn("\n      if:", first)
        self.assertIn("      if: steps.download.outcome == 'failure'", retry.splitlines())
        self.assertNotIn("continue-on-error:", retry)
        self.assertNotIn("continue-on-error:", handoff)
        self.assertNotIn("\n      if:", handoff)

    def test_only_the_successful_download_supplies_the_destination(self):
        # Arrange
        action = ROOT / ".github" / "actions" / "download-artifact" / "action.yml"
        # WHY: Doka.Scim job 161892736046 left 65 of 66 reports behind. Mixing attempts
        # could include a partial report even after a successful retry.
        # https://github.com/actions/download-artifact/blob/9000827ccba6bdab643e8b6fd33ac0654aef8333/action.yml
        selection = "SUFFIX: ${{ steps.download.outcome == 'success' && 'first' || 'retry' }}"

        # Act
        parts = steps(action)
        first, retry = [part for part in parts if "uses: actions/download-artifact@" in part]
        handoff = command_step(parts, "mv --")

        # Assert
        self.assertEqual(next(line for line in first.splitlines() if "uses:" in line),
                         next(line for line in retry.splitlines() if "uses:" in line))

        for part, suffix in ((first, "first"), (retry, "retry")):
            self.assertIn("        name: ${{ inputs.name }}", part.splitlines())
            self.assertIn("        pattern: ${{ inputs.pattern }}", part.splitlines())
            self.assertIn("        path: ${{ inputs.path }}." + suffix, part.splitlines())

        self.assertIn("        " + selection, handoff.splitlines())
        self.assertIn("        DESTINATION: ${{ inputs.path }}", handoff.splitlines())
        self.assertIn('mv -- "$DESTINATION.$SUFFIX" "$DESTINATION"', handoff)

    def test_dependency_review_joins_only_nonempty_exception_lists(self):
        # Arrange
        path = WORKFLOWS / "dependency-review.yml"

        # WHY: The runner evaluates this expression before either check runs. Pin the folded expression
        # so a missing fallback cannot discard an additional-only list or introduce an empty entry.
        # https://docs.github.com/en/actions/reference/workflows-and-actions/expressions#operators
        expected = ("${{ inputs.license-exceptions && inputs.additional-license-exceptions "
                    "&& format('{0},{1}', inputs.license-exceptions, inputs.additional-license-exceptions) "
                    "|| inputs.license-exceptions || inputs.additional-license-exceptions }}")

        # Act
        workflow = path.read_text(encoding="utf-8")
        value = re.search(r"^      LICENSE_EXCEPTIONS: >-\n((?:        .+\n)+)", workflow, re.MULTILINE)

        # Assert
        self.assertIsNotNone(value)
        self.assertEqual(expected, " ".join(line[8:] for line in value[1].splitlines()))

    def test_dependency_review_uses_the_same_exceptions_for_both_checks(self):
        # Arrange
        path = WORKFLOWS / "dependency-review.yml"
        enabled = "if: ${{ env.LICENSE_EXCEPTIONS != '' }}"

        # Act
        parts = steps(path)
        checkout = command_step(parts, "actions/checkout@")
        review = command_step(parts, "actions/dependency-review-action@")
        guard = command_step(parts, "license_exceptions.py")

        # Assert
        self.assertIn(enabled, checkout)
        self.assertIn("allow-dependencies-licenses: ${{ env.LICENSE_EXCEPTIONS }}", review)
        self.assertIn(enabled, guard)
        self.assertIn('--exceptions "$LICENSE_EXCEPTIONS"', guard)
        self.assertNotIn("LICENSE_EXCEPTIONS:", guard)

    def test_first_step_can_be_unnamed(self):
        # Arrange
        workflow = ("on:\n  push:\n    tags:\n      - 'v*'\n"
                    "jobs:\n  release:\n    steps:\n      - uses: actions/checkout@v7\n"
                    "      - name: Publish\n        run: publish\n")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "release.yml"
            path.write_text(workflow, encoding="ascii")

            # Act
            first, second = steps(path)

        # Assert
        self.assertIn("uses: actions/checkout@v7", first)
        self.assertIn("name: Publish", second)

    def test_base_fetches_configure_gh_in_the_step_that_has_the_token(self):
        # Arrange
        workflows = ("change-scope.yml", "release-pr-attestation.yml")
        for workflow in workflows:
            with self.subTest(workflow=workflow):
                # Act
                fetch = command_step(steps(WORKFLOWS / workflow), "git fetch --no-tags --depth=1")

                # Assert
                self.assertIn("GH_TOKEN: ${{ github.token }}", fetch)
                self.assertIn("gh auth setup-git --hostname github.com", fetch)
                self.assertLess(fetch.index("gh auth setup-git"), fetch.index("git fetch"))

    def test_release_git_reads_configure_the_helper_in_their_job(self):
        # Arrange
        cases = (("release-candidate.yml", "tag-readiness --root"), ("release.yml", "self-release --root"))
        for workflow, command in cases:
            with self.subTest(workflow=workflow):
                # Act
                git_read = command_step(steps(WORKFLOWS / workflow), command)

                # Assert
                self.assertIn("GH_TOKEN: ${{ github.token }}", git_read)
                self.assertIn("gh auth setup-git --hostname github.com", git_read)
                self.assertLess(git_read.index("gh auth setup-git"), git_read.index(command))

    def test_dotnet_executes_from_the_product_checkout_even_for_a_shared_project(self):
        # Arrange
        workflows = ("release-candidate.yml", "package-check.yml")
        action = ROOT / ".github" / "actions" / "release-publish" / "action.yml"

        for workflow in workflows:
            with self.subTest(workflow=workflow):
                # Act
                symbols = command_step(steps(WORKFLOWS / workflow), "dotnet run --project")

                # Assert
                self.assertIn("working-directory: repository", symbols)
                self.assertIn('"$GITHUB_WORKSPACE/.workflows/tools/NuGetSymbols/NuGetSymbols.csproj"', symbols)

        # Act
        push = command_step(steps(action), "dotnet nuget push")

        # Assert
        self.assertIn("working-directory: repository", push)

    def test_publication_requests_a_key_and_pushes_only_what_is_missing(self):
        # Arrange
        action = ROOT / ".github" / "actions" / "release-publish" / "action.yml"
        parts = steps(action)

        # Act
        login = command_step(parts, "NuGet/login@")
        push = command_step(parts, "dotnet nuget push")
        pending = command_step(parts, "pending-packages")

        # Assert
        self.assertIn("id: pending", pending)
        for step in (login, push):
            self.assertIn("if: steps.pending.outputs.push == 'true'", step)
        for loop in push.split("done < ")[:2]:
            self.assertLess(loop.rindex("recheck"), loop.index("dotnet nuget push"))
        symbol_loop = push.split("done < ")[1]
        self.assertLess(symbol_loop.index("symbol-pending"), symbol_loop.rindex("recheck"))

    def test_stage_and_sbom_jobs_read_the_attested_candidate_of_its_attempt(self):
        # Arrange
        workflow = (WORKFLOWS / "release-candidate.yml").read_text(encoding="utf-8")

        # Act
        jobs = dict(re.findall(r"^  ([a-z-]+):\n((?:^(?:    .*|[ \t]*)\n)*)", workflow, flags=re.MULTILINE))
        candidate, stage, sbom, tag_check = jobs["candidate"], jobs["stage"], jobs["sbom"], jobs["tag-check"]

        # Assert
        self.assertNotIn("contents: write", candidate)
        self.assertNotIn("tools.release_publication stage", candidate)
        self.assertIn('echo "name=release-candidate-$VERSION-attempt-$ATTEMPT" >> "$GITHUB_OUTPUT"', candidate)
        self.assertIn("artifact: ${{ steps.artifact.outputs.name }}", candidate)
        for job in (stage, sbom):
            self.assertIn("name: ${{ needs.candidate.outputs.artifact }}", job)
        self.assertIn("contents: write", stage)
        self.assertIn("group: ${{ github.repository }}-candidate-${{ inputs.version }}", stage)
        self.assertLess(stage.index("assemble-candidate --handoff"), stage.index("tools.release_publication stage"))
        self.assertIn("needs: [candidate, stage, sbom]", tag_check)

    def test_unsupported_runners_fail_before_checkout(self):
        # Arrange
        action = ROOT / ".github" / "actions" / "release-publish" / "action.yml"
        linux_x64 = ("runner.os != 'Linux'", "runner.arch != 'X64'")
        hosted_linux = ("runner.environment != 'github-hosted'", "runner.os != 'Linux'")
        cases = (
            (WORKFLOWS / "api-reference.yml", linux_x64),
            (WORKFLOWS / "package-check.yml", linux_x64),
            (WORKFLOWS / "release-candidate.yml", (*hosted_linux, "runner.arch != 'X64'")),
            (WORKFLOWS / "release-pr-attestation.yml", hosted_linux),
            (WORKFLOWS / "release-qualification.yml", hosted_linux),
            (WORKFLOWS / "architecture-document.yml", ("runner.os != 'Linux'",)),
            (WORKFLOWS / "workflow-lint.yml", linux_x64),
            (action, ("runner.environment != 'github-hosted'",)),
        )
        for path, conditions in cases:
            with self.subTest(workflow=path):
                # Act
                first_step = steps(path)[0]

                # Assert
                self.assertNotIn("uses: actions/checkout@", first_step)
                for condition in conditions:
                    self.assertIn(condition, first_step)
                self.assertIn("exit 1", first_step)
