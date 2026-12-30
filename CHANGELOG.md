# Changelog

Versions follow Semantic Versioning: a major version (below 1.0.0 a minor
version) changes a workflow input or output, a tool's command line, or the
schema of a policy file (`.github/release-policy.json`,
`.github/coverage-policy.json`). Callers pin a commit SHA with the version as
a comment; Dependabot updates both.

The first version is 0.1.0. A version is the SSH-signed tag `v<version>` on a
commit of `main` whose Self Check passed on GitHub; `release.yml` publishes it
as an immutable GitHub release with the notes of its section. Until then its
entries stay under Unreleased.

## [Unreleased]

## [0.16.0] - 2026-12-30

### Changed

- PR qualification now requires an explicit JSON `false` for
  `pull_request.draft` in the triggering event. Drafts and missing or
  malformed flags fail before any signing inputs are written. Existing
  v1 and v2 attestations and release verification remain unchanged.
- The [product CI examples](docs/workflows/pull-requests.md#draft-pull-requests)
  defer CI and Dependency Review until ready, including transitions without
  a push. Converting back to draft requests cancellation. [Migrate both
  callers](docs/guides/adopt-the-workflows.md#deferring-product-ci-for-drafts)
  on the existing pin before upgrading to v0.16.0.

### Fixed

- Long navigation menus of the DocFX site scroll inside the window and take
  the width of their titles. Before, entries below the window edge could not
  be reached. A site changes with its next release on the new pin.

## [0.15.1] - 2026-12-29

### Fixed

- PR attestations, release qualification and scheduled checks read jobs in
  pages of 25. Job and artifact listings reject missing rows and duplicate
  IDs. Runs with exactly 1,000 artifacts are now accepted. Qualification
  fails if the latest matching test result has expired, even when an
  earlier attempt's artifact is still available.
- The shared GitHub client retries transient GET failures up to twice within
  the request budget and respects GitHub's rate limits and `Retry-After`.
  Only the affected page, ZIP or release asset is requested again.
  The client never replays writes. HTTP errors name
  the status and distinguish job, branch and content reads.
- Coverage, package checks, qualification and candidate jobs retry a failed
  artifact download once in a separate directory. Only the successful
  download supplies files to the next step.

### Changed

- Self Check uploads a small file, downloads it through the shared
  composite action before checkout and compares the bytes on every run.

## [0.15.0] - 2026-12-28

### Added

- Pull requests can opt into `reduced` checks for an isolated set of Python
  files and changes to report titles or order. Declare `reduced` in
  `.github/change-scope.json` and pass `reduced-skippable` to
  `required-gate.yml`. Update the caller and workflow pins together.
  The policy change itself runs the full checks.
- `release-pr-attestation.yml` signs reduced changes with
  `pr-qualification-v2`. Full and documentation changes keep v1.
  Release qualification and the local tag check verify each intermediate
  tree and its protected gates back to a full run. Mixed chains add
  `qualificationSteps` to the release predicate's protected gates.
- Schema 1 of `.github/quality-dashboard.json` accepts the optional
  `reportLinkHosts`: up to 32 exact host names that links in
  **Quality > Reports** may open in a new tab. The reports need no changes
  and their sandbox gets no additional permission. Without the field, links
  to other sites stay blocked. Earlier readers reject the field, so update
  the workflow pins first.

### Fixed

- Change scope now recognizes computed file names in MSBuild task
  parameters and escaped quotes and separators in `Exec` commands.
  Changes to these build inputs require full checks.
- Release and local tag checks follow signed bases along the candidate's
  first-parent history. An unmerged revert can no longer send the search
  back to the same change. Local checkouts need history through the base
  of the full qualification.
- Change-scope policies reject duplicate JSON keys and symbolic links
  rather than silently accepting a different set of paths.
- In Chrome, a click on a link to a blocked site no longer replaces the
  report with an error page.

## [0.14.1] - 2026-12-25

### Fixed

- `coverage-gate.yml` applies the first branch floor of an assembly in the
  pull request that brings its first branches, as it already did for a
  critical class. Before, the `null` of the base branch replaced it and the
  pull request could not pass.
- A pull request that removes the last branch of an assembly or a critical
  class passes when it sets the branch floor to `null`. Before, the floor of
  the base branch stayed in force and failed without branches. A proposed
  `null` now fails if any branches remain, even at full coverage.
- The gate requires every package still shipped by the pull request to
  have a coverage entry of its own. A retained base entry could hide a
  missing threshold until after the merge.

### Changed

- Pull requests must meet the higher of the existing and proposed numeric
  coverage floors for each assembly and critical class, separately for
  lines and branches. Previously a raise took effect only after the merge.

## [0.14.0] - 2026-12-24

### Added

- `dependency-review.yml` accepts `additional-license-exceptions`: reviewed
  packages of the calling repository in addition to `license-exceptions`,
  whose value still replaces the default list.
- License exceptions accept Python packages as `pkg:pypi/name@version`, with
  the normalized name. As for NuGet, an exception applies only to the exact
  reviewed version.

### Changed

- License exceptions that name two versions of one package fail. Before, the
  last entry silently applied.
- A license exception with a percent-encoded name fails. The action would have
  exempted every version of that package.
- License exceptions reject invalid package names, version ranges and
  wildcards even when the package is absent from the dependency comparison.

## [0.13.0] - 2026-12-22

### Added

- `release.metadata` of `.github/release-policy.json` accepts the optional
  `packageLicenses`: the license a single package must carry instead of
  `license`, for example `MIT AND Unicode-3.0` for a package that also ships
  third-party data. It names only packages of `release.packages`. Policies
  without the field are checked as before. Earlier readers reject the field,
  so update the workflow and publication action pins first.

### Changed

- Change Scope treats new content of an existing image below a declared path
  as documentation when its only build reference is a plain NuGet pack
  entry. Other build inputs still require the full check. Declare
  `assets/**` in `.github/change-scope.json` to use it. An added, removed or
  renamed packed image still runs the full check.

### Fixed

- Change Scope now requires the full check for relative input paths inside
  `Exec` arguments, file reads such as `ReadAllText` and item transforms
  passed to tasks such as `Copy`. This also protects packed images.
- Package checks reject multiple license elements in a primary package
  even when the first one matches the policy.
- Change Scope no longer takes every file for a build input because a project
  names the repository root in a property or lists computed item paths. In
  NestedSet and SafeMigrations every documentation change ran the full check.

## [0.12.0] - 2026-12-15

### Changed

- A critical class of `.github/coverage-policy.json` now also counts the
  classes that the compiler generates from its async methods and iterators,
  for example `Calc/<LaterAsync>d__2`. Assembly values do not change. A
  critical class can fall below its floor, or need a branch floor instead of
  `null`, once its async code counts. Set the first branch floor in the same
  pull request as the pin update. It applies immediately to that class,
  while existing numeric floors stay protected.
- `coverage-evidence.json` names this rule in `measurement.criticalClasses`.
  Evidence of earlier releases stays valid and is checked by the earlier
  rule. Qualification requires the field for the current candidate.
  Earlier readers reject the new field, so update the workflow and
  publication action pins together.
- The quality dashboard also marks the generated classes of a critical class
  as critical.

## [0.11.0] - 2026-12-15

### Added

- `release-qualification.yml` accepts the optional `quality-reports` input
  for up to eight self-contained HTML reports from a product job. The
  qualification and `candidate.json` bind each report's ID, filename and
  SHA-256 digest. Staging retries preserve the original bytes.
- `api-reference.yml` builds **Quality > Reports** from verified release
  assets, even after the workflow artifacts expire. Only reports of the
  release that owns the site appear. Each report opens in a sandboxed
  frame with working section links and separate in-memory storage.
- To opt in, update the workflow and publication action pins together
  before adding `reports` to schema 1 of `.github/quality-dashboard.json`.
  Earlier readers reject that field. Existing callers need no changes
  to keep their current dashboard.

### Fixed

- Change Scope keeps removed and renamed MSBuild inputs in the full check,
  even when the last file in a referenced directory disappears.
- Pages rechecks the dashboard settings under the deployment lock, including
  disabled dashboards, and compares release assets beyond the first page.
- Coverage evidence must agree with the gate's assessment of the recorded
  assembly and critical class measurements.
- Stable release reruns verify that GitHub Latest points to the published
  version or a newer stable one. Once published, a rerun pushes neither
  primary packages nor symbols.
- Dashboard history and exports omit the overall coverage change when the
  compared releases measure different assemblies.
- The upload self-check distinguishes YAML comments from quoted and literal
  path content and checks the value of the compression level.
- Policy, dashboard, evidence and publication readers require integer schema
  versions. JSON booleans and floating-point values no longer select version 1.
- The publication example explains when nuget.org checks the environment
  claim and which environment protections the action verifies.

## [0.10.1] - 2026-12-11

### Fixed

- `package-check.yml` and `release-candidate.yml` accept a package with
  several target frameworks when the SDK of the repository has no targeting
  pack for one of them, for example `net10.0;net11.0` with SDK 11. The
  isolated consumer restored the missing pack and the packs of frameworks it
  does not reference as package downloads, `sbom-tool` listed them as
  components, and the check failed with `The SBOM components differ from the
  closure`. The consumer now restores without targeting pack downloads, so the
  SBOM lists only the package and its dependency closure; a download that
  still appears fails the check with the downloaded packages named.

## [0.10.0] - 2026-12-07

### Changed

- `api-reference.yml` needs `actions: write` instead of `actions: read`. A
  caller changes the permission of the job that calls it, in the release
  workflow and in the workflow that builds the site of a released tag again;
  without it the run does not start.
- `api-reference.yml` deploys only in a run on the default branch. A run on
  another branch builds its tag and starts the caller's site workflow on the
  default branch; the new input `site-workflow` names that file and defaults
  to `api-reference.yml`. A repository with a maintenance line needs that
  workflow on its default branch, as `examples/api-reference.yml`.
- `api-reference.yml` builds a published tag in the configuration its
  attested qualification records, also when the tag is the released one;
  `pack-configuration` applies only where none is recorded. A run that builds
  a tag again therefore no longer depends on the default of its caller.

### Fixed

- The release run of a maintenance line no longer ends with a failed
  `api-reference / Deploy` after the release is published. The `github-pages`
  environment admits the default branch only, and the run tried to deploy the
  rebuilt site of the highest stable release from its own branch.

## [0.9.0] - 2026-12-06

### Changed

- `api-reference.yml` needs `actions: read`. A caller adds the permission to
  the job that calls it, in the release workflow and in the workflow that
  builds the site of a released tag again; without it the run does not start.
- The test page of the quality dashboard shows one row per run of a test
  project, named by the artifact of the run, instead of one
  sum over all runs. The sum read as a number of tests that no run has. The
  overview and the charts count runs instead of executions.

### Added

- The release qualification records for every result file the artifact it
  comes from and its passed and skipped results in the attested
  qualification. `quality-evidence.json` keeps its format, so a site build
  pinned to an earlier version still reads every release.
- The release qualification downloads the result artifacts itself, each into
  a directory of its name, so the recorded run is the artifact also when only
  one artifact matches or an archive holds directories. After a re-run it
  takes the newest artifact of each name, as before.
- For a release qualified before, the site build downloads the result files
  of the release run and counts every file whose digest the evidence names.
  When the artifacts have expired, the row of the project holds the sum and
  says so.

## [0.8.4] - 2026-12-06

### Fixed

- The release qualification no longer rejects a test ID that occurs twice.
  Under VSTest the ID of a test follows from its name, so a project that runs
  the same tests against several database engines, or a theory whose rows are
  not enumerated at discovery, failed the qualification with correct results.
  A result counted twice is now recognized by the file: the qualification
  rejects two result files with the same content.

### Changed

- The quality badges have the form of the workflow status badge of GitHub:
  rounded corners, a vertical gradient in both halves, a text shadow and an
  icon in front of the label. The labels start with a capital letter
  ("Line coverage", "Branch coverage", "Quality gate"). The step from 75 to
  90 percent is yellow instead of yellow-green, and the value has dark text
  on green and yellow and white text on orange and red. File names and the
  steps 90, 75 and 50 are unchanged.
- The test table of the quality dashboard names its columns "Passed
  executions", "Skipped executions" and "Runs" instead of "Passed", "Skipped"
  and "Result files", because the numbers add up every run of a project.

## [0.8.3] - 2026-12-06

### Changed

- `api-reference.yml` reads `.github/quality-dashboard.json` from the default
  branch and no longer from the released tag. Before, a repository that
  enabled the dashboard after a release got its Quality section and badges
  only with the next release, although the evidence of the published release
  was among its assets.
- `api-reference.yml` builds the site with DocFX 2.82.0 instead of 2.81.0.
- The description of the workflows moved from the README to `docs/`: one page
  each for the workflows of pull requests, releases, release lines and
  repository checks, two guides, the tools, and `docs/README.md` as the index.
  The text is unchanged.

### Added

- `examples/api-reference.yml` is a workflow a repository starts by hand to
  build the site of a released tag again.
- `.github/CODEOWNERS` requests a review from the maintainers' team for every
  pull request.

## [0.8.2] - 2026-12-06

### Changed

- `change-scope` no longer searches source text for the names of declared
  documents. The search guessed from words whether a test or script reads a
  document, so a test folder `Performance` made every file below
  `docs/performance/` a full change. The policy is now overruled only by
  protected file types, project directories and the paths a project includes
  or packs; a repository's tests must not read a declared path. The result
  of `classify` has no `references` field anymore.

### Fixed

- `change-scope` treats the decision index `index.json` that
  `madr-check index write` generates below a declared path as documentation.
  Before, a change that updated a decision record and its index was a full
  change.

## [0.8.1] - 2026-12-06

### Added

- The README describes how an existing repository adopts the workflows: the
  content of the adopting pull request, the checks that use the policy of
  the checkout while `main` has none, the repository settings to change
  before the merge, and that a version which changes the schema of the
  release policy is updated on every active line together.

### Changed

- `.github/dependabot-template.yml` may carry its own ignore rule for a
  framework package when it lists only the update types `semver-minor` and
  `semver-patch`. Before, every template rule for a framework package was
  rejected, so a repository could not keep a framework package on a reviewed
  patch range. The ceiling of the next major stays the generator's.
- The check of the template's ignore rules reads each rule to its end and
  compares names as Dependabot does. Before, it compared only identical
  names, so a version range for `Prefix.Package` passed although the policy
  lists `Prefix.*`. A template with such a rule now fails, and so does an
  ignore rule of a `dotnet-sdk` or `nuget` entry that does not start with
  `- dependency-name: <name>` or carries a comment at the end of a line.

### Fixed

- The pull request that adds the first `.github/release-policy.json` of a
  repository failed `release-pr-attestation.yml` with "GitHub request
  returned an unsuccessful HTTP status": the attestation read the policy on
  `main`, which did not exist yet, although `release-policy-check.yml`
  accepts that case. The merge of that pull request therefore had no
  qualification and could not be released. While `main` has no policy, the
  attestation of a pull request into `main` now takes the gates from the
  policy of the checkout, which the policy check of the same pull request
  validates; with a policy on `main`, the gates still come from `main`.

## [0.8.0] - 2026-12-03

### Changed

- **Breaking:** `.github/coverage-policy.json` requires the fields `patch` and
  `regression`. Each is `null` (the value is only reported) or an object of
  numbers (the threshold holds). Add both fields in the pull request that
  updates the pin; that pull request passes, because the gate requires only
  the previous fields on the base branch.
- `coverage-gate.yml` holds a pull request to the thresholds its base branch
  already declares: the floors of existing assemblies and critical classes,
  `evidenceMaxAgeSeconds` and `patch` come from the protected base branch,
  while the entries stay the pull request's. Before, a pull request could
  lower the floors it was checked against.
- **Breaking:** the caller of `api-reference.yml` grants
  `attestations: read`. The workflow has a new first job that names the tags
  to build; a release that does not own the site also builds the owner's
  site when the owner has a dashboard.
- `coverage-policy.json` with a repeated JSON name is rejected; before, the
  last value silently won.
- A report with a line number below 1 is rejected.

### Added

- `coverage-gate.yml` writes `coverage-evidence.json` (identity, report
  digests, enforced policy, measured lines, findings) and uploads it as the
  artifact named by the new output `evidence-artifact`. The new input
  `release-version` marks the measurement of a release candidate.
- `python3 -m tools.coverage` runs the gate as a package, with the new
  options `--base-repository`, `--base-ref`, `--evidence-out`,
  `--repository-root`, `--context` and `--release-version`.

- `release-qualification.yml` takes the coverage evidence of the run
  (input `coverage-evidence-artifact`), checks that it is the candidate's
  (repository, commit, tree, version, run, tool commit, passed gate, the
  policy of the checkout), writes `quality-evidence.json` with the test and
  gate results, and names both files with their SHA-256 in the new field
  `evidence` of the `release-qualification-v1` predicate. Its new output
  `evidence-artifact` names the artifact with both files.
- `release-candidate.yml` takes that artifact (input `evidence-artifact`),
  lists both files in the new field `evidence` of `candidate.json` and
  stages them as release assets. Publication accepts them only with the
  digests the qualification attested and only as evidence of the same
  commit, tree, version and line.
- `.github/quality-dashboard.json` (`schemaVersion`, `enabled`,
  `includePrereleases`, `publishSourceText`) enables the quality dashboard
  of a repository. With `enabled: true` a candidate qualifies only with
  coverage evidence. Without the file nothing changes: the predicate and
  the manifest keep their earlier form.
- The predicate documentation lists the `packageValidation` fields added in
  0.6.0 and states when a field may be added to a predicate.

- `api-reference.yml` adds the quality dashboard to the site of a repository
  that enables it: pages for coverage, history, source, tests, gates and
  provenance, drawn with a vendored Apache ECharts 6.1.0, plus three badges.
  The data comes from the evidence assets of all releases, each verified
  against the attested candidate manifest.
- `coverage-gate.yml` measures the patch coverage of a pull request (the
  lines it adds) and enforces `patch` of the coverage policy.
- `release-qualification.yml` compares the candidate's coverage with the
  previous release of its line and enforces `regression`.

### Fixed

- The coverage gate ended with a Python traceback instead of a diagnosis for
  a report whose `hits`, `number` or `timestamp` is not a number and for a
  release policy without `release.packages`.

## [0.7.1] - 2026-12-03

### Fixed

- A pull request that updated a caller to 0.7.0 failed
  `release-policy-check.yml` and `package-check.yml` with "Release policy on
  main is invalid": both validated the whole policy on `main`, which still
  lacked `release.metadata` and `release.packageRules`, and 0.6 rejected the
  two blocks in the pull request itself. The advice of 0.7.0 to add them
  before updating could not be followed. The policy check and the pull
  request attestation now read and validate only `lines` and `qualification`
  on `main`, so the base line and the gates still come from `main`.
- `package-check.yml` checked a pull request's packages against `main`'s
  `release.packages` and metadata, so a pull request that added or removed a
  package could never pass. It now uses the release policy of the checkout,
  which the policy check of the same pull request validates; the release
  candidate repeats the package checks against `main` before publication.

## [0.7.0] - 2026-12-02

### Changed

- `.github/release-policy.json` requires `release.metadata` with `authors`
  (a list), `license` (type `expression` or `file` and its value) and
  `projectUrl`, and `release.packageRules` with `tags`, `description`,
  `rootLicense` and `xmlDocumentation`, each `true` or `false`. A policy
  without both blocks fails validation; add them before updating to this
  version.
- `package-check.yml` and `release-candidate.yml` compare every package with
  `release.metadata` and, for each rule set to `true`, require tags, an own
  description (not the SDK's `Package Description`), `LICENSE` at the
  package root or an XML documentation file next to every assembly under
  `lib/`.
- The isolated consumer rejects `Microsoft.CodeAnalysis.PublicApiAnalyzers`
  in a package's dependency graph.

## [0.6.3] - 2026-12-01

### Changed

- `decision-records.yml` and `api-reference.yml` run `madr-check` 0.2.0, and
  `architecture-document.yml` runs `as-built-dotnet` 0.2.0. Both read
  Markdown, HTML and paths through parsers, so a spelling of a link, anchor or
  path that 0.1 passed can now be reported. `as-built` also ends a run on a
  file or decisions directory it cannot read instead of treating it as empty.
- `workflow-lint.yml` runs zizmor 1.33.1.

## [0.6.2] - 2026-11-28

### Fixed

- The candidate job failed with "The new draft of v<version> is not visible
  yet" when GitHub had not listed a release right after `gh release create`.
  It now waits for the new draft up to 30 times 10 seconds, as SafeMigrations
  does.
- The stage deleted and replaced an uploaded asset that differed from the
  candidate whenever the listing showed no `candidate.json`. A listing that
  lagged could so replace an SBOM of a complete draft and leave its manifest
  naming removed bytes. As in MySql, an uploaded asset is never deleted now;
  one that differs stops the stage, and the remedy is a new draft. Only
  empty `starter` assets are deleted; any other unfinished asset stops the
  stage, and none counts as complete or is downloaded.
- The `Tag check` read the draft and its attestations once, about a second
  after the SBOM jobs attested them; MySql, SafeMigrations and NestedSet
  verify against the bundle the attesting job wrote. Both draft checks are now
  repeated every 10 seconds for up to a minute while they fail, so a lagging
  listing or an older attestation of the same package found first cannot end
  them early.
- `gh attestation verify` fetched at most 30 attestations of a subject before
  the release code selected the one of its run; it now fetches up to 1000.
- A symbol package was pushed from a list made before all pushes, and a 404 of
  nuget.org or its symbol server could push a package or a symbol package
  again after the release was published. Each symbol package is now asked for
  again before its push, a run that finds the release published pushes
  nothing, and the recheck right before every push and before the credential
  requires a confirmed draft.
- The candidate job generated the SBOMs and staged them in one job, so a
  re-run after a failed upload built other SBOMs, which the draft refuses. As
  in MySql and SafeMigrations, the candidate job hands its attested text files
  to a separate stage job as an artifact of its attempt, and the stage job
  rebuilds the candidate from them and the packages artifact with every
  attested digest; a re-run of the stage or SBOM jobs reads the same files.
- The package validation built each project with the pack's configuration and
  version on a restore without them, which fails with `NETSDK1005` when the
  target framework depends on them. Each project is now restored in locked
  mode with the same properties right before its build.
- The API reference split the project list at spaces, and a re-run of its
  build uploaded a second `github-pages` artifact that `deploy-pages` refuses.
  The projects are passed as a JSON array, and every build attempt uploads its
  own artifact, whose name the deploy job takes from the build.

## [0.6.1] - 2026-11-27

### Fixed

- The publish action pushed every symbol package on every run, also when
  resuming at a published release; nuget.org accepts such a repeated symbol
  package and replaces the available one. It now asks the symbol server for
  each Portable PDB first and pushes only the symbol packages whose PDBs are
  not served, as MySql does. Only a 404 counts as not served; other bytes for
  any PDB or an unclear answer such as 429 or 503 stop the run before a key is
  requested.
- `NuGet/login` and the push run only when a package or a symbol package is
  missing, so a run with nothing to publish requests no key.
- Authority, environment and the signed tag are checked again before the key
  is requested and before every single push, not once before all pushes.
- Tag verification, the `Tag check` of `release-candidate.yml` and
  `pre-tag-check` read `.github/allowed_signers` from the current head of
  `main` instead of the candidate commit. A key removed there no longer
  counts for any tag, also when a run resumes days later.

### Changed

- The README has a table of contents, task headings in the infinitive and
  `# v<version>` in its example pins instead of outdated versions. It is the
  authoritative description of each workflow; `docs/overview.md` says so,
  shows how the workflows work together, gives every diagram `accTitle` and
  `accDescr`, drops the numbers from its headings and corrects two outdated
  statements (product repositories do call the workflows; the release
  admission is signed by the product's release workflow).

## [0.6.0] - 2026-11-27

### Added

- `release-qualification.yml` validates the exact release archives with
  `Microsoft.DotNet.ApiCompat.Tool` of the checkout's SDK version, with the
  settings the pack would use and the baseline from nuget.org, and records
  each archive with its SHA-256. New optional inputs: `packages-artifact`
  (default `packages`) and `pack-configuration` (default `Release`). A new
  candidate must match the recorded archives; candidates qualified before
  stay publishable.

### Fixed

- The qualification reads `EnablePackageValidation` in the pack
  configuration and version instead of the project's default configuration.

- `api-reference.yml` deploys the site only when the tag's release is
  published and immutable. A publish job whose NuGet readback is still
  pending ends without failing while the release stays a draft; the site
  of such a version was deployed before. Re-running the publish job also
  re-runs the workflow, which then deploys.
- A stable release replaces the site only when no published release has a
  higher version, so a maintenance release of an older line no longer
  replaces the API of a newer one; before the first stable version the
  highest pre-release is shown. The release list is read page by page.
- The caller example gives the `api-reference` job the condition
  `!cancelled() && needs.publish.result == 'success'`. Without it the job
  was skipped in Tabular's resumed run 45908860276, because the skipped
  `candidate` job passed its skip on through `publish`.
- The reason given for pushing every symbol package on every run states
  what nuget.org does: it refuses a symbol package with 409 only while one
  of that version validates, and otherwise replaces the available one with
  the same bytes.
- `change-scope.yml`, `release-pr-attestation.yml`, the tag check of
  `release-candidate.yml` and `release.yml` configure the GitHub CLI
  credential helper in the step that reads with Git and give that step
  `GH_TOKEN`. Before, the helper was configured in a step of its own while
  the reading step had no token, or the reading step had a token and no
  helper.
- `api-reference.yml` checks out `refs/tags/<tag>`, so a branch of the same
  name can no longer replace the released source. Its deploy job checks
  again under the Pages lock whether the release replaces the site, and
  waiting deployments queue instead of replacing each other.
- `api-reference.yml` selects the project of a package by its
  MSBuild-evaluated `PackageId` and `IsPackable`, so a `PackageId` from
  `Directory.Build.props` is found. Selection, restore and the DocFX
  metadata use the pack's configuration and the tag's version; the new
  optional input `pack-configuration` defaults to `Release`.
- The symbol check of `release-candidate.yml` and `package-check.yml` and
  the NuGet push of `release-publish` run from the product checkout, so its
  `global.json` selects the SDK.
- The coverage gate joins a report's file names with its source root and
  removes only an explicit checkout prefix; two files of the same name in
  different directories are no longer merged. The new optional input
  `source-checkout-roots` names checkouts of other report jobs.
- `pr-assign.yml` treats only HTTP 404 as an author who cannot be assigned;
  other API and transport failures fail the job.
- Jobs whose pinned tools need Linux x64, or whose attestations must come from
  a GitHub-hosted runner, fail with a clear message on any other runner.

## [0.5.1] - 2026-11-26

### Fixed

- The publish job no longer requests an OIDC token of its own to read its
  environment and defining workflow. That request returned HTTP 400 in the
  first real publication (Tabular run 45886213179) and stopped it before any
  write. As in MySql, SafeMigrations and NestedSet, only `NuGet/login` and
  `actions/attest` request the token, and nuget.org compares its workflow
  file and environment with the Trusted Publishing policy; the tools still
  check the run's release workflow and the environment's reviewers and branch
  grants.

## [0.5.0] - 2026-11-26

### Added

- The candidate and `package-check.yml` require an exact pin `[<version>]`
  wherever a package depends on another package of the candidate whose
  assemblies grant it their internals.
- `release-candidate.yml` has a `Tag check` job after the SBOM jobs. It checks
  in the release line's own run that the draft holds this run's candidate and
  passes the publish verification, and repeats the checks before tagging.
- `examples/pre-tag-check.sh`, copied to `eng/pre-tag-check.sh` of a product
  repository, runs `pre-tag` with this repository at the commit the line's
  release workflow pins, without a checkout of this repository.

### Changed

- `pre-tag` runs before the candidate starts and checks the line, the version,
  the pull request qualification and the signing setup, including
  `gpg.ssh.allowedSignersFile` for `git tag -v`; the draft checks moved to
  the `Tag check` job, and it no longer prints a tag command.
- The `coverage-gate.yml` section of the README names how coverlet.collector,
  coverlet.MTP and Microsoft.CodeCoverage differ in report file names, nested
  class names and measured branches.
- The coverage gate also reads coverlet.MTP reports under the name the tool
  writes, `coverage.cobertura.<timestamp>.xml` with an optional prefix, so a
  caller no longer has to rename them.

### Fixed

- The qualification reads the skip reason of TRX files from the Microsoft
  Testing Platform (`--report-xunit-trx`, `Output/StdOut`) as well as from
  VSTest (`--logger trx`, `Output/ErrorInfo/Message`), chosen by the test
  adapter each test names, and refuses a TRX file of an adapter whose layout is
  not known. Before, every skip in a Microsoft Testing Platform result failed
  as a skip without a reason.

## [0.4.0] - 2026-11-25

### Changed

- The publication is the composite action `.github/actions/release-publish`
  instead of the reusable workflow `release-publish.yml`, which is removed.
  nuget.org Trusted Publishing accepts only a token whose `job_workflow_ref`
  names the policy's workflow file in the product repository, and a job of a
  reusable workflow from this repository names this repository there. The
  product repository defines the `publish` job in its release workflow with
  `environment`, permissions, concurrency and timeout, and passes the tag and
  `nuget-user` to the action.
- The publish job reads its own OIDC token and requires the policy's
  repository, `release.environment` and `release.workflowPath` in its
  `repository`, `environment` and `job_workflow_ref` claims.
- The release admission is signed by the product repository's release
  workflow and verified with that workflow as signer.
- `workflow-lint.yml` audits `.github/actions` with zizmor when it exists.

## [0.3.0] - 2026-11-25

### Added

- `api-reference.yml`: after a publication, builds the API reference of the
  shipped packages and the documents under `docs/` with DocFX 2.81.0 from the
  released tag and deploys it to GitHub Pages. A pre-release replaces the site
  only while no stable release exists. The navigation follows a fixed format
  of `docs/README.md` and lists the decision records from the index that
  `madr-check` writes. Links to repository files outside the site point to
  GitHub at the released tag; the checkout keeps its relative links.
- `architecture-document.yml`: restores the solution and holds
  `docs/architecture.md` to the code with `as-built-dotnet` 0.1.0, a container
  image pinned by digest, without network and on read-only mounts.

### Changed

- The release preflight accepts only the Keep a Changelog heading
  `## [X.Y.Z] - YYYY-MM-DD`; the form `## X.Y.Z (YYYY-MM-DD)` now fails.
  The link reference definitions at the end of the file stay out of the
  release notes of the oldest version.
- `decision-records.yml` runs `madr-check` 0.1.1.
- `pre-tag` runs every check, also after a failure, and prints one `OK` or
  `FAIL` line per check with a remedy, the number of failed checks, and the
  tag and push commands when all pass. It exits with 1 when a check failed.

## [0.2.0] - 2026-11-24

### Added

- `decision-records.yml`: holds `docs/decisions` to the Doka MADR Enterprise
  Profile 1.0 with `madr-check` 0.1.0, a container image pinned by digest
  that runs without network on a read-only checkout.

## [0.1.1] - 2026-11-24

### Added

- MIT license, the same as in the other Doka Labs repositories.

### Fixed

- The CI example in the README calls `release-pr-attestation.yml` with
  `always()`, so documentation-only pull requests are attested as the release
  qualification requires.
- `coverage-gate.yml` joins each Cobertura file name with the report's source
  root before merging. Reports of test projects that instrument a different
  set of assemblies name the same file differently, so the gate counted those
  lines twice and measured too little. A report with several source roots now
  fails, because its relative file names are ambiguous.

## [0.1.0] - 2026-11-23

### Added

- `dependency-audit.yml`: audit of every project file for known direct and
  transitive vulnerabilities.
- `dependency-review.yml`: dependency review with exact-version license
  exceptions.
- `workflow-lint.yml`: actionlint, zizmor and shellcheck.
- `coverage-gate.yml`: per-assembly and per-class coverage thresholds.
- `code-style.yml`: warning-level C# style and unnecessary usings.
- `package-check.yml`: candidate package checks for pull request packages.
- `pr-assign.yml`: assigns the author of a pull request, bots excluded.
- `change-scope.yml` and `required-gate.yml`: documentation-only pull
  requests skip the heavy jobs; the release qualification traces them back to
  a fully qualified tree.
- Release lines: `release-policy-check.yml`, `release-lines-coordinator.yml`,
  `release-line-guard.yml`.
- Qualification: `release-pr-attestation.yml`, `release-qualification.yml`.
- Releases: `release-preflight.yml`, `release-candidate.yml`,
  `release-publish.yml`, and the local `pre-tag` check.
- `self-check.yml`: lint and tool tests of this repository.
- `release.yml`: immutable release of this repository when its signed version
  tag is pushed.
