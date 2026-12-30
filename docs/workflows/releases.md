# Releases

Before a release, the maintainer checks the release line on their own machine
with `eng/pre-tag-check.sh VERSION` in the product repository, a copy of
`examples/pre-tag-check.sh`. The script reads the one `doka-labs/workflows`
commit that the line's `release-candidate.yml` pins, fetches exactly that
commit into a temporary directory and runs `python3 -m tools.release_publication
pre-tag` there, so each line checks with its own version and no checkout of
this repository is needed. It needs `git`, a signed-in `gh` and `python3`,
writes nothing, and reports one line `OK` or `FAIL` with a remedy per check:
the changelog section, the origin repository, immutable releases, a clean
checkout on the current head of the line, the tag and the version unused, no
other version tag on the commit, the pull request qualification of the
commit's tree, and the signing setup (`gpg.format` ssh, `user.signingkey`, the
key in `.github/allowed_signers` of the current head of `main` and in
`gpg.ssh.allowedSignersFile` for `git tag -v`). A check whose input failed
says what it waits for.

The product checkout needs the [first-parent history](pull-requests.md#how-a-release-finds-the-qualifying-pull-requests)
through the signed base of the full qualification. A [shallow clone](https://git-scm.com/docs/shallow)
works if it contains that history. If the boundary hides a required base,
[deepen the clone](https://git-scm.com/docs/git-fetch#Documentation/git-fetch.txt---deepenltdepthgt)
or use `git fetch --unshallow` from a complete upstream and repeat the check.
The release workflow already checks out the full history.

The release itself is one `release-candidate.yml` per product repository,
started by `workflow_dispatch` on a release line with the version. It calls
these workflows, with the repository's own build, test and package jobs
between them:

1. `release-preflight.yml`: the run is on the current head of a line that may
   qualify or publish the version, and `CHANGELOG.md` has a dated section for
   it (`## [X.Y.Z] - YYYY-MM-DD`, the only accepted form). If a draft release
   with a candidate exists for the version, the run resumes with publication
   without repeating tests, but only when the draft passes the publish job's own
   verification: every asset uploaded unchanged, the provenance and exactly the
   staged SBOMs attested, and the release qualification. Otherwise it stops
   and names what is missing.
2. The repository's jobs build, test and pack. They upload the TRX results and
   one artifact with every `.nupkg` and its `.snupkg`; the candidate generates
   the SBOMs itself.
3. `release-qualification.yml`: the line and version fit the release policy,
   the commit's tree carries a [verified PR qualification](pull-requests.md#how-a-release-finds-the-qualifying-pull-requests)
   through any documentation and reduced changes back to a full run, the candidate's
   own gate jobs succeeded and the TRX results of every test project are
   complete: every test project has results, no test failed, a skip has a
   reason and its project is named in the policy, and no result file occurs
   twice. The same test may occur in several result files, for example once
   per database engine; every result counts. Every release package must come from a project that sets
   `EnablePackageValidation` in the pack configuration (`pack-configuration`,
   default `Release`). The job builds those projects, installs
   `Microsoft.DotNet.ApiCompat.Tool` of the checkout's SDK version from its
   signature-verified nuget.org archive and validates the exact archives of
   the `packages-artifact` (default `packages`) with the settings the SDK's
   pack would use: suppression files, `NoWarn`, strict modes, rules, the
   references of each target framework unless
   `RunPackageValidationWithoutReferences` is set, and the baseline of
   `PackageValidationBaselineVersion`, downloaded and verified from
   nuget.org. A `PackageValidationBaselinePath` fails the qualification,
   because a local file cannot be proven. The qualification records each validated archive with its
   SHA-256; a new candidate must match them, and candidates qualified before
   0.6.0 stay publishable.
4. `release-candidate.yml`: checks package identity, source binding and the
   metadata and payload of `package-check.yml`, restores each package in an isolated consumer from the candidate bytes and
   requires the restored archives to be byte-identical, generates one SPDX 2.2
   SBOM per package from that consumer with `sbom-tool` 4.1.5 and validates it,
   requires the SBOM to list exactly the package's dependency closure (the
   consumer downloads no targeting packs, also for a package with several
   target frameworks the SDK has no pack for),
   verifies each Portable PDB against its assembly (`tools/NuGetSymbols`),
   attests build provenance and the SBOMs, and hands the candidate's text files
   to the stage and SBOM jobs as an artifact of its attempt. The stage job
   rebuilds the candidate from them and the packages artifact, every file with
   its attested digest, and stores it as a draft release; after `gh release create` it waits up to 30
   times 10 seconds until GitHub lists the new draft, and it never deletes or
   replaces an uploaded asset, so a re-run of a failed stage job uploads the
   same bytes. It requires an exact pin `[<version>]` wherever a package depends
   on another package of the candidate whose assemblies grant it their
   internals (`InternalsVisibleTo`).
5. The `Tag check` job of `release-candidate.yml`, after the stage and SBOM jobs, checks
   in the same run, and so with the `doka-labs/workflows` version the release
   line pins: the changelog section, the tag and the version still unused, no
   other version tag on the commit, the draft holding this run's candidate and
   passing the publish job's verification (both draft checks are repeated
   every 10 seconds for up to a minute while they fail), and a key in
   `.github/allowed_signers` of the current head of `main`. The draft exists
   only in this run, and the other checks are repeated because the line or
   nuget.org can change after the local check. Its summary lists one line `OK` or `FAIL` per check.
   When all pass and the publish job waits for approval, the maintainer
   creates the SSH-signed annotated tag `v<version>` on the candidate commit in
   their checkout of the line, verifies it with `git tag -v` and pushes only
   that tag. Until the push the tag is local and can be deleted; a pushed tag
   blocks a new candidate for its version, so a broken candidate is deleted
   before tagging, not after.
6. The `publish` job of the repository's release workflow runs in the
   publisher environment and calls the composite action
   `.github/actions/release-publish` of this repository. After approval it
   rechecks the assets against their attestations, the policy on `main`, the
   reviewers and branch grants of `release.environment`, that the run comes
   from `release.workflowPath`, and the signed tag against
   `.github/allowed_signers` of the current head of `main`, so a key removed
   there stops counting at once, also for older tags; it then attests the
   admission.
   The tools request no OIDC token of their own; nuget.org compares the token
   of `NuGet/login` with the Trusted Publishing policy. Before
   pushing, it checks the existing Latest release and verifies the current
   draft assets. It requests a NuGet key and pushes only when nuget.org does
   not hold a package yet or the symbol server does not serve a package's
   Portable PDBs yet (a 404; an unclear answer stops the run before the key is
   requested), and checks again before every single push; a run that
   resumes at a published release writes nothing to nuget.org. It reads every
   package back signed and every Portable PDB from the symbol server,
   restores every package from nuget.org only in an isolated consumer,
   compares the current draft with the candidate
   once more, then publishes the immutable release and requires its whole asset
   inventory to equal the candidate. For stable releases it also checks
   that Latest is the same version or a newer immutable stable release with
   a verified tag. A rerun repeats the check without publishing again.
   If the readback is still pending after one hour, the job ends without
   failure and re-running it continues.

The publish job is an action called from the product repository's own job, not
a reusable workflow, because nuget.org Trusted Publishing compares the token's
`job_workflow_ref` with the policy's workflow file in the product repository; a
job of a reusable workflow from `doka-labs/workflows` names this repository
there and is refused. An action keeps the calling job's token. The calling job
sets `environment`, the permissions `contents: write`, `actions: read`,
`id-token: write` and `attestations: write`, one queue per repository, and the
timeout, as in the example below. The release admission is therefore signed by
the product repository's release workflow. Configure the Trusted Publishing
policy on nuget.org with the repository owner, the repository, the workflow
file `release-candidate.yml` (the file name of `release.workflowPath`) and the
environment `nuget`, and store the nuget.org profile name as the environment
secret `NUGET_USER`.

Run the candidate workflow on GitHub-hosted Linux x64 for the pinned SBOM
tool and verifiable attestations. Release qualification and PR attestation
require GitHub-hosted Linux, and publication requires a GitHub-hosted runner.

The job token cannot read whether immutable releases are enabled: the setting
needs the Administration permission, which a `GITHUB_TOKEN` never has. Enforce
it for the product repository in the organization settings; `pre-tag` reads it
with the maintainer's credentials, and the publish job fails when the
published release is not immutable.

```yaml
name: Release Candidate

on:
  workflow_dispatch:
    inputs:
      version:
        type: string
        required: true
      qualification-only:
        type: boolean
        default: false

permissions:
  contents: read

jobs:
  preflight:
    permissions:
      contents: write
      attestations: read
    uses: doka-labs/workflows/.github/workflows/release-preflight.yml@<commit-sha> # v<version>
    with:
      version: ${{ inputs.version }}
      qualification-only: ${{ inputs.qualification-only }}

  build:
    needs: preflight
    if: needs.preflight.outputs.resume == 'false'
    runs-on: ubuntu-26.04
    steps:
      - run: echo "Build, test, pack; upload test-results-*, coverage-* and the packages artifact."

  # WHY: Only for a repository with .github/quality-dashboard.json: the candidate's own coverage measurement,
  # whose evidence the qualification binds. Name the job as a candidate-produced gate in the release policy.
  coverage:
    needs: [preflight, build]
    if: needs.preflight.outputs.resume == 'false'
    permissions:
      contents: read
      actions: read
    uses: doka-labs/workflows/.github/workflows/coverage-gate.yml@<commit-sha> # v<version>
    with:
      reports-pattern: coverage-*
      release-version: ${{ inputs.version }}

  qualification:
    needs: [preflight, build, coverage]
    if: needs.preflight.outputs.resume == 'false'
    permissions:
      contents: read
      actions: read
      id-token: write
      attestations: write
    uses: doka-labs/workflows/.github/workflows/release-qualification.yml@<commit-sha> # v<version>
    with:
      version: ${{ inputs.version }}
      qualification-only: ${{ inputs.qualification-only }}
      test-results-pattern: test-results-*
      coverage-evidence-artifact: ${{ needs.coverage.outputs.evidence-artifact }}

  candidate:
    needs: [preflight, qualification]
    if: needs.preflight.outputs.resume == 'false' && !inputs.qualification-only
    permissions:
      contents: write
      actions: read
      id-token: write
      attestations: write
    uses: doka-labs/workflows/.github/workflows/release-candidate.yml@<commit-sha> # v<version>
    with:
      version: ${{ inputs.version }}
      packages-artifact: packages
      evidence-artifact: ${{ needs.qualification.outputs.evidence-artifact }}

  publish:
    needs: [preflight, candidate]
    if: ${{ !cancelled() && !inputs.qualification-only && (needs.candidate.result == 'success' || needs.preflight.outputs.resume == 'true') }}
    # WHY: contents write lists the draft and publishes the release; id-token signs the admission and obtains the
    # NuGet credential through Trusted Publishing; attestations write stores the admission. actions read is the
    # repository permission of "GET /repos/{owner}/{repo}/environments/{environment_name}" and of its deployment
    # branch policies, which the environment check reads.
    # https://learn.microsoft.com/nuget/nuget-org/trusted-publishing
    # https://docs.github.com/en/rest/authentication/permissions-required-for-github-apps
    permissions:
      contents: write
      actions: read
      id-token: write
      attestations: write

    # WHY: Use release.environment here and in the nuget.org Trusted Publishing policy. The action checks
    # reviewers and branch grants. nuget.org checks the job's environment claim when issuing a key only
    # if its policy names the environment.
    # https://learn.microsoft.com/en-us/nuget/nuget-org/trusted-publishing#required-token-claims
    environment: nuget

    # WHY: Publications of one repository run one after another and are never cancelled midway; queue: max keeps
    # up to 100 waiting. https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idconcurrency
    concurrency:
      group: ${{ github.repository }}-publication
      cancel-in-progress: false
      queue: max

    # WHY: The newest generally available GitHub-hosted Ubuntu image.
    # https://github.com/actions/runner-images/issues/14747
    runs-on: ubuntu-26.04

    # WHY: Successful publish jobs took up to 60.1 minutes (NestedSet) and 46.6 minutes (MySql) in 31 runs; the NuGet
    # readback alone may wait one hour. 180 minutes is NestedSet's limit.
    timeout-minutes: 180
    steps:
      - uses: doka-labs/workflows/.github/actions/release-publish@<commit-sha> # v<version>
        with:
          tag: ${{ needs.preflight.outputs.tag }}
          nuget-user: ${{ secrets.NUGET_USER }}

  # WHY: A resumed run skips candidate, and a skip passes to every job that needs it unless the job has its own
  # condition. https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idneeds
  api-reference:
    needs: [preflight, publish]
    if: ${{ !cancelled() && needs.publish.result == 'success' }}
    permissions:
      contents: read
      attestations: read
      actions: write
      pages: write
      id-token: write
    uses: doka-labs/workflows/.github/workflows/api-reference.yml@<commit-sha> # v<version>
    with:
      tag: ${{ needs.preflight.outputs.tag }}
```

## `api-reference.yml`

Runs after the publication and builds a DocFX 2.82.0 site from the released
tag: the API reference of every package in `release.packages` of the release
policy and every Markdown file under `docs/`. The project of a package is the
packable project under `src/` whose MSBuild-evaluated `PackageId` is the package
ID. Selection, restore and DocFX use the tag's version and the
`pack-configuration` that built the packages, `Release` by default.
The tool writes the site sources into `.docfx/` of the checkout: `docfx.json`,
`toc.yml`, `README.md` as `index.md`, a copy of `docs/` and the shared styles;
a repository that has `.docfx/` fails, and nothing else of the checkout
changes. DocFX builds with warnings as errors, so a missing XML comment or a
broken link fails the run.

The styles make long navigation menus as wide as their titles and scroll them
inside the window, so every document stays reachable. A published site gets
them with the next release that pins v0.16.0 or later.

### Quality dashboard

A repository with `.github/quality-dashboard.json` gets a `Quality` section
in the same site:

```json
{
  "schemaVersion": 1,
  "enabled": true,
  "includePrereleases": true,
  "publishSourceText": false
}
```

The four fields above are required. [Repository reports](#repository-reports) and their link hosts are optional.
`includePrereleases` adds pre-releases to the
history; `publishSourceText` publishes the text of the measured source files
of each release, read from that release's commit, and belongs only in a
public repository. The file holds presentation only: thresholds live in
`.github/coverage-policy.json`.

The site build reads the file from the default branch, not from the released
tag. A repository can therefore enable the dashboard after a release: merge
the file, then build the site of the highest stable release again with a
workflow of its own that calls `api-reference.yml` for that tag, as
`examples/api-reference.yml` does. The evidence of that release must already
be among its assets; the release qualification requires it only while the
checkout it qualifies enables the dashboard.

The evidence travels with the release:

1. `coverage-gate.yml` in the release run measures the candidate and uploads
   `coverage-evidence.json`.
2. `release-qualification.yml` checks that the evidence is this candidate's
   (repository, commit, tree, version, run, tool commit, passed gate, policy
   of the checkout), compares the totals with the nearest lower release of
   the same line that has evidence and fails when the drop exceeds
   `regression` of the coverage policy, writes `quality-evidence.json` (test
   and gate results, the comparison) and attests both files by digest.
   Totals are compared only for the same assemblies; otherwise the common
   assemblies are shown and nothing is enforced.
3. `release-candidate.yml` lists both files in `candidate.json` and stages
   them as release assets; publication accepts them only with the attested
   digests.

The site is built from the release assets alone. For each release the
workflow verifies the provenance attestation of `candidate.json` and the
digest of each evidence file against it; a release that names evidence it
cannot verify fails the build and the published site is kept. A release
without evidence, such as every release before the dashboard was enabled, is
shown as a gap; nothing is added to an immutable release.

The pages show coverage per assembly and class with the floors of that
release, a treemap and hotspots, the history with a comparison of any two
releases, every measured line with a link to the file at the release's
commit, the runs of every test project, the gates and the provenance of the
numbers. Each page holds a table of the documentation release that needs no
JavaScript. Charts use Apache ECharts 6.1.0, which the site serves itself;
`tools/quality_dashboard/assets/vendor/echarts.lock.json` names its source and
digests. To update it, replace the three files from the new npm package,
update the lock file and run the tool tests.

The badges are drawn in the form of the workflow status badge of GitHub:
rounded, with a vertical gradient in both halves and an icon in front of the
label. The icons are three files of Octicons 19.43.0 under
`tools/quality_dashboard/icons/`, with their license;
`octicons.lock.json` there names their source and digests. The site
publishes the license as `quality/badges/LICENSE-octicons.txt`, and every
badge names it. The color of a
coverage badge follows the percentage alone, in the steps 90, 75 and 50:
green and yellow with dark text, orange and red with white text.

The release that owns the site is the highest stable one. When another
release is published (a maintenance release, or a pre-release after a stable
release) and the owner has a dashboard, the workflow also builds the owner's
site again, so its history shows the new release. Each site is built in the
configuration the attested qualification of its release records for its
packages; `pack-configuration` applies to a release qualified before 0.6.0
and to one the release list does not hold yet.

Under the Pages deployment lock the workflow rechecks which tag owns the
site and compares the selected build's dashboard settings with the default
branch, including a disabled dashboard or a missing settings file. For an
enabled dashboard it also compares the releases and all pages of their
asset listings, including releases at GitHub's [1,000-asset limit](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases#storage-and-bandwidth-quotas).
A missing fingerprint or a mismatch stops deployment.
Run the workflow again to rebuild the site with the current inputs.

The caller grants
`attestations: read` and `actions: write` in addition to the Pages
permissions.

Only a run on the default branch deploys. A release run on another branch,
such as a maintenance line, builds its own tag, so a broken document still
fails it, and then starts the workflow named by `site-workflow` (default
`api-reference.yml`, as `examples/api-reference.yml`) on the default branch
with the released tag. That run builds the tag and the owner of the site with
the version of these workflows the default branch pins, and deploys. Starting
it is what `actions: write` is for; the release run ends when the start is
accepted and does not wait for the deployment.

The test page shows one row per run of a test project, for example one per
database engine, named by the artifact of the run. Since
0.9.0 the attested qualification of a release records the run and the counts
of every result file, and the site build reads them from there;
`quality-evidence.json` keeps its format, so a site build pinned to an
earlier version still reads every release. For a release qualified before,
the site build downloads the result files of the release run, counts every
file whose digest the evidence names, and shows the same rows; when the
artifacts have expired the row holds the sum and says so.

Badges for the documentation release:

```markdown
[![Line coverage](https://<owner>.github.io/<repository>/quality/badges/line-coverage.svg)](https://<owner>.github.io/<repository>/quality/coverage.html)
[![Branch coverage](https://<owner>.github.io/<repository>/quality/badges/branch-coverage.svg)](https://<owner>.github.io/<repository>/quality/coverage.html)
[![Quality gate](https://<owner>.github.io/<repository>/quality/badges/quality-gate.svg)](https://<owner>.github.io/<repository>/quality/gates.html)
```

A preview with synthetic releases needs no token: generate site sources with
`python3 -m tools.quality_dashboard preview --stage <directory with docfx.json and toc.yml>`,
build them with DocFX and serve `_site` with
`python3 -m http.server --bind 127.0.0.1 --directory <stage>/_site`. Its
numbers are invented and its repository is named `doka-labs/Fixture`.

Documents keep relative links to any file of the repository, which the
checkers read. In the copy, a link to a repository file the site does not
hold (source, tests, samples, `LICENSE`) becomes a link to that file on GitHub
at the released tag, `blob/<tag>/<path>` or `tree/<tag>/<path>` for a
directory, as DocFX projects link source. A link to a document or image under
`docs/` stays relative, a link to `README.md` points to `index.md`, and a link
to a path the repository does not have stays as written, so DocFX reports it.
Code blocks and code spans are not changed. A link that leaves the
repository, an image outside `docs/`, and an embedded file (`[!code...]`,
`[!INCLUDE...]`) fail.

The navigation follows `docs/README.md`. Each document kind is a section
`## Tutorials`, `## How-to guides`, `## Reference` or `## Explanation`, in any
subset and in this order on the site; each section is a table whose header is
`| Document | Purpose |` and whose rows are `| [Title](path.md) | purpose |`
with a relative link that stays under `docs/`:

```markdown
## Tutorials

| Document | Purpose |
| --- | --- |
| [Getting started](guides/getting-started.md) | First import and export |
```

A repository with decision records in `docs/decisions` links
`decisions/README.md` exactly once, in the Explanation table. Before the
build, `madr-check` 0.2.0, the same image as in `decision-records.yml`, writes
`index.md` and `index.json` into the checkout with `index write --profile
doka`; it fails when a record does not satisfy the profile. The site lists
below that row first the index, then each record from `index.json` as
`<id> <title>`, sorted by id, with `(superseded)`, `(rejected)` or
`(deprecated)` appended to a record that is not binding or no longer
recommended. The tool reads only `schema_version`, `id`,
`title`, `status` and `path`, and fails on a `schema_version` other than 1.

The site on GitHub Pages shows the highest published stable version, and
before the first stable version the highest pre-release: a release replaces
it only when no published release has a higher version, so a maintenance
release of an older line keeps it. Nothing is deployed while the tag's release
is not a published, immutable release, as after a publish job whose NuGet
readback is still pending; re-running that job re-runs this workflow. The
site is built for every release either way. The deploy job checks eligibility
again while holding the shared Pages deployment lock, and the build checks out
`refs/tags/<tag>`, never a branch of the same name. Use a Linux x64 runner for
the pinned DocFX archive.
Set the repository's Pages source to GitHub Actions before the first release.
The `github-pages` environment deploys only from the branches it allows; it
allows the default branch, and no maintenance branch needs to be added.

### Repository reports

A product can contribute self-contained HTML to **Quality > Reports**.
The product runs its own tests against the candidate, decides which failures
block release and prepares public, reviewed output. The dashboard never
interprets a report as a passed gate. Never include credentials, personal
data, private logs or sensitive fixtures, even in hidden fields or scripts.
The original HTML is a public release asset even if hidden from the site.

Repository reports require workflows 0.11.0 or later. Pin `coverage-gate.yml`,
`release-qualification.yml`, `release-candidate.yml`, the `release-publish`
action and `api-reference.yml` to the same release commit **before** enabling
reports. Update the default branch and maintained release lines, including
the workflow that rebuilds Pages. Earlier settings readers reject the new field,
and older candidate tools do not understand the new delivery. No change
is needed for repositories that omit both options.

#### Deliver reports in the release run

Use the existing coverage evidence flow. Add a product job named
`product-reports` that needs preflight, skips on resume and checks out
the candidate. After generating and reviewing the reports, include this
step in that job. Keep archive mode enabled and list only the individual
files, in one directory. Do not upload nested archives.

```yaml
      - name: Upload public reports
        id: upload
        uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2
        with:
          name: quality-reports-v${{ inputs.version }}-${{ github.run_attempt }}-${{ job.check_run_id }}
          path: out/scim-compliance.html
          if-no-files-found: error
```

Expose these outputs on the producer job. Take the attempt from that
job because a partial rerun can reuse a successful earlier upload.

```yaml
    outputs:
      artifact: ${{ steps.upload.outputs.artifact-id }}
      digest: ${{ steps.upload.outputs.artifact-digest }}
      attempt: ${{ github.run_attempt }}
      check: ${{ job.check_run_id }}
```

Add `product-reports` to the existing qualification job's `needs` list
and add this string to its `with` block. Keep the declaration here so
missing outputs fail validation instead of disabling delivery.

```yaml
      quality-reports: >-
        {"artifactId":"${{ needs.product-reports.outputs.artifact }}",
         "digest":"${{ needs.product-reports.outputs.digest }}",
         "attempt":"${{ needs.product-reports.outputs.attempt }}",
         "checkRunId":"${{ needs.product-reports.outputs.check }}",
         "reports":[{"id":"scim-compliance","asset":"scim-compliance.html"}]}
```

The optional input defaults to an empty string. A declaration requires
one to eight unique IDs and filenames and an exact match to the archive.
Use lowercase ASCII letters and digits, with single interior hyphens.
IDs are at most 64 characters. Filenames are at most 128 characters
including the required `.html` extension. Each file must be nonempty
UTF-8, at most 4 MiB, with scripts, styles and data embedded.

The [artifact API](https://docs.github.com/en/rest/actions/artifacts#get-an-artifact)
identifies a run and commit. It does not identify the uploading job.
The caller is trusted to forward the upload step's ID and digest directly
through [job outputs](https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#needs-context).
Qualification checks the exact artifact, name, ZIP digest and successful
[producer attempt](https://docs.github.com/en/rest/actions/workflow-jobs#list-jobs-for-a-workflow-run-attempt).
The [qualification predicate](../predicates/release-qualification-v1.md)
and `candidate.json` bind the ID, filename and SHA-256 of each file.
The existing evidence handoff preserves the bytes across staging retries.
A completed draft resumes from its assets. An expired upload before
qualification requires rerunning its producer.

#### Select reports for the site

Add the optional `reports` array to the enabled schema 1 settings in
`.github/quality-dashboard.json` on the default branch.

```json
{
  "schemaVersion": 1,
  "enabled": true,
  "includePrereleases": true,
  "publishSourceText": false,
  "reports": [
    {"id": "scim-compliance", "title": "SCIM 2.0 Compliance", "asset": "scim-compliance.html"}
  ]
}
```

Use distinct printable titles of up to 120 characters. Selection and order
follow the array. Only matching ID and asset pairs of the documentation
release appear. Older releases require no backfill. With no matches the
menu entry disappears. The build verifies promised assets even when hidden.
Missing or changed files stop deployment. The site can be rebuilt after
Actions artifacts expire.

The stable address is `quality/reports/scim-compliance/` under the project
path. It shows the release and tested commit. Direct visits use the same
[sandbox](https://html.spec.whatwg.org/multipage/iframe-embed-object.html#attr-iframe-sandbox)
as navigation from the index. Pages serves no raw copy. Inline scripts
can run, but cannot read the parent DOM or site storage. The report gets
separate in-memory replacements for `localStorage` and `sessionStorage`.
Both reset when the report reloads. Links such as `<a href="#section">`
and fragment-only `history.replaceState` calls stay in the report frame.
External dependencies, fetch, forms and popups are blocked. Only publish
trusted documents. Isolation does not sanitize their contents.

Links to other sites do nothing by default. To let readers follow them,
list the hosts next to `reports`:

```json
{
  "schemaVersion": 1,
  "enabled": true,
  "includePrereleases": true,
  "publishSourceText": false,
  "reports": [
    {"id": "scim-compliance", "title": "SCIM 2.0 Compliance", "asset": "scim-compliance.html"}
  ],
  "reportLinkHosts": ["github.com", "www.rfc-editor.org"]
}
```

Update workflow pins before adding this field. Earlier readers reject it.
The list applies to all reports on the site. List up to 32 distinct lowercase
ASCII host names with at least two labels, without scheme, port, path or
wildcard. Each entry matches exactly one host. For example, `github.com`
does not include `gist.github.com`. An absent or empty list permits no hosts.

On a left or middle click the page around the report requests a new tab
for an HTTPS link to a listed host, with or without `target="_blank"`.
Links such as `//github.com/` inherit the page's scheme. Credentials,
nonstandard ports and HTTP destinations are refused. The browser can
still block the new tab. The report keeps its sandbox and stays in place.

Older Firefox versions can block even a click on a listed link because
the surrounding page opens the tab after receiving a message from the
report. [Firefox 134 changed how popup blocking uses transient user activation](https://github.com/mozilla/release-notes/blob/master/releases/firefox-134.0-release.json).
With popup blocking enabled, the [Playwright 1.49 Firefox 132 build](https://github.com/microsoft/playwright/blob/v1.49.0/packages/playwright-core/browsers.json)
was reported to block these requests. Firefox 162.0.2 opened the tabs
in a separate test. Browser settings still apply. The report itself has
no permission to open popups.

The page checks the frame that sent the request and its own
[transient user activation](https://html.spec.whatwg.org/multipage/interaction.html#activation-notification).
This is a window-wide check. During activation a report script can request
any HTTPS path on a listed host. The list covers the initial destination
only. A site can redirect the reader elsewhere. List only hosts that may
receive data from the report.
