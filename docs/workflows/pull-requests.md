# Pull requests

## `code-style.yml`

Restores the solution (`--locked-mode` unless `locked-mode` is `false`) and
runs the two checks MySql, SafeMigrations and NestedSet run today, without
changing files: `dotnet format <solution> style --severity warn
--verify-no-changes --no-restore`, and the same with `--diagnostics IDE0005
--severity hidden` for unnecessary usings. Whitespace is not checked.

## `package-check.yml`

Checks the packages of a pull request with the candidate's checks, without
writing anything: package identity and source binding, exactly the packages
of `release.packages`, the authors, license and project URL of
`release.metadata`, the rules switched on in `release.packageRules`, Portable
PDBs against their assemblies, the exact pin
between packages that share internals, an isolated consumer per package that
must restore the exact bytes without test tooling or
`Microsoft.CodeAnalysis.PublicApiAnalyzers` in its graph, and a validated SBOM
per package. The checks use the release policy of the checkout, so a pull
request that adds a package or updates the policy is checked against its own
policy; the release candidate repeats them against the policy on `main`. The
caller's build job uploads every `.nupkg` and `.snupkg` as one artifact and
passes the packed version.
Use a Linux x64 runner for the pinned SBOM tool. The symbol check runs with
the SDK selected by the product's `global.json`.

## `pr-assign.yml`

Assigns the author of a new or reopened pull request, so lists show who
drives it. Bots such as Dependabot are left out, and so are pull requests from
forks, whose token is read-only. An author GitHub reports as ineligible gets
a notice. API and transport failures fail the job.

```yaml
name: Pull Request

on:
  pull_request:
    types:
      - opened
      - reopened

permissions: {}

jobs:
  assign:
    permissions:
      pull-requests: write
    uses: doka-labs/workflows/.github/workflows/pr-assign.yml@<commit-sha> # v<version>
```

## `decision-records.yml`

Holds `docs/decisions` to the Doka MADR Enterprise Profile 1.0 with
`madr-check` 0.2.0, run as the container image
`ghcr.io/kdominic89/madr-check` pinned by digest, without network and on a
read-only mount of the checkout: `validate --profile doka` checks every
record, and `index check --profile doka` fails on a stale or partial generated
index; a directory without an index passes. The profile is fixed, so a
repository cannot leave it by changing the keys of its records. The job needs
`contents: read` only. Decision records are documentation, so the caller runs
the job for `docs` pull requests too and does not list it as skippable in
`required-gate.yml`.

The digest sits in a `run` block, which Dependabot does not read; a new
`madr-check` version is pinned in this workflow by hand and released as a new
version of this repository.

```yaml
jobs:
  decision-records:
    uses: doka-labs/workflows/.github/workflows/decision-records.yml@<commit-sha> # v<version>
```

## `architecture-document.yml`

Holds `docs/architecture.md` to the code with `as-built-dotnet` 0.2.0, run as
the container image `ghcr.io/kdominic89/as-built-dotnet` pinned by digest,
without network. The job restores `solution` on the runner (`--locked-mode`
unless `locked-mode` is `false`), because the checker tells a call into a
package from any other name only from the restored assets. It then mounts the
checkout and the NuGet package folder read-only at the paths the restore
wrote and runs `check docs/architecture.md`.

The check fails when a diagram or table the document carries and the checker
owns differs from the code, when an item `` `A` does not use `B` `` does not
hold, on a broken link, on a diagram without `accTitle` and `accDescr`, and on
an absolute machine path or a non-ASCII character outside diagrams and
tables. A repository without `docs/architecture.md` fails. The checker owns a
Mermaid block by its `accTitle` (`System context`, `Package dependencies`,
`Areas of <project>`, `Verification`, `Reach of <Type.Member>`) and a table by
its header (`| Area | Uses |`, `| Area | Decisions |`) under a heading that
names a project; it adds no block and leaves every other line as it is.
Locally, the same image with `write` instead of `check` and a writable mount
rewrites the owned blocks.

The job needs `contents: read` only. The document describes the code, so the
caller runs the job for `docs` pull requests too and does not list it as
skippable in `required-gate.yml`. The digest sits in a `run` block, which
Dependabot does not read; a new checker version is pinned in this workflow by
hand and released as a new version of this repository.

```yaml
jobs:
  architecture-document:
    uses: doka-labs/workflows/.github/workflows/architecture-document.yml@<commit-sha> # v<version>
    with:
      solution: Doka.Example.slnx
```

## Draft pull requests

The product repository owns the [pull request events](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request)
and job conditions in **both** CI and [Dependency Review](repository-checks.md).
Changing the reusable workflow pin alone cannot defer either workflow.
The draft transitions below assume GitHub supplies the PR's draft flag.

| Event | Product CI and Dependency Review |
|---|---|
| Open, reopen or push to a draft | Skip the calls before allocating runners. GitHub may still show skipped jobs. |
| Open or reopen ready, push while ready, or mark ready without pushing | Run both workflows. Compute scope from the entire current merge diff, including any reversions. |
| Convert to draft | Request cancellation of the previous run in each workflow and skip the new calls. |
| Scheduled or manual CI, or a configured push to main | Full CI, no PR attestation. Dependency Review listens only to pull requests. |

Keep author assignment on `opened` and `reopened` even for drafts. Independent
checks such as CodeQL retain their own triggers. On ready runs, guard each
independent CI root and the gate with the same [YAML anchor](https://docs.github.com/en/actions/reference/workflows-and-actions/reusing-workflow-configurations#yaml-anchors-and-aliases).
Matrix jobs already depend on scope through [needs](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idneeds).
Audit jobs using `always()` separately. Never interpret a missing scope as a
partial check. Informational conformance stays outside the gate.

### Missing pull request data

GitHub documents [empty payloads for fork pull requests](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request).
With a [missing property](https://docs.github.com/en/actions/reference/workflows-and-actions/contexts),
the [comparison](https://docs.github.com/en/actions/reference/workflows-and-actions/expressions#operators)
`draft != true` allows jobs to start. This is deliberate. Skipping an unknown
PR could suppress required checks. A fork draft can therefore consume runners,
and jobs needing the base SHA can fail. The same condition keeps scheduled
and manual CI enabled. CI groups PR runs by their [merge ref](https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#github-context)
(`refs/pull/<number>/merge`). Dependency Review uses that ref when the PR
number is absent. This separates PRs but cannot supply missing event data
or grant signing permissions.

### Rapid transitions and cancellation

Use the UI or a user-authenticated CLI for transitions. Do not rely on
[GITHUB_TOKEN triggering another workflow](https://docs.github.com/en/actions/concepts/security/github_token#when-github_token-triggers-workflow-runs).
Resolve merge conflicts before expecting pull request runs. Keep the same
[concurrency group](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)
across transitions of one PR within each workflow. The CI example gives
each push, scheduled run and manual run its own group using [github.run_id](https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#github-context).
Successive merges to `main` therefore preserve both running and pending checks.

GitHub orders runs by when they start waiting for the group. Dispatch
order can differ. During a quick return
to ready, a delayed draft run could cancel the ready run in either workflow.
After both groups settle, check both runs against the current head and base.
If a current ready run was cancelled, [re-run that ready event](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs).
If the tested revision has changed, trigger fresh PR checks instead.
[Cancellation](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-cancellation)
can race a completed signature. It cannot revoke one.

### PR attestation

Since v0.16.0, preparing a PR attestation requires the JSON boolean `false`
in `pull_request.draft` of the [triggering event](https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#github-context).
A missing field, `null`, `0`, `"false"` or a draft fails preparation even with
green gates. A [re-run](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs)
uses the original event. Re-running an earlier ready run can consume runners
while the PR is a draft. Re-running a draft cannot qualify it after marking
it ready. Existing signed trees remain subject to the same release checks.
See the [migration and merge checks](../guides/adopt-the-workflows.md#deferring-product-ci-for-drafts).

## Documentation-only changes

`change-scope.yml` classifies a pull request by `git diff` between its base
and the tested merge commit. A change is `docs` only when every changed path
matches `documentation` in `.github/change-scope.json` and the checks below
find no dependency. Other changes are `full` unless the repository opts into
[reduced checks](#reduced-checks). Events other than pull requests are always
`full`. The repository declares its documentation independent of every
skipped build, test and package check. The workflow does not search source
text for a test or tool that reads a document. Never documentation, whatever
the policy lists:

- `.github/**` (the policy itself included), `global.json`, source, MSBuild
  (`.csproj`, `.fsproj`, `.vbproj`, `.sqlproj`, `.props`, `.targets`, `.proj`,
  `.projitems`, `.shproj`), analyzer and signing configuration
  (`.editorconfig`, `.globalconfig`, `.ruleset`, `.snk`, `.rsp`, `.resx`),
  JSON, YAML, Python and shell files, and tracked symbolic links; the one
  JSON file that can be documentation is the decision index `index.json`
  that `madr-check index write` generates below a declared path, in its
  documented form with `schema_version` 1 and only tracked Markdown records
  of its own directory; it stays protected below `.github/`;
- everything below a project directory, because SDK projects include the files
  of their directory by default;
- literal input paths in MSBuild items, properties and task parameters
  (except for the image case below). The check resolves them from the
  declaring file and project directories and follows symbolic links and
  MSBuild escapes. This includes deleted inputs, the old path of a rename and the
  last file removed from a referenced directory, even through a symbolic
  link to the repository root. A file name built from a
  property the repository sets matches its values, or every file when a
  script or workflow sets it. Markdown and declared documents set no property.
  A property that names the repository root counts as the paths built from it
  (`$(RepositoryRoot)/samples/**/*.cs`), and as the whole repository when it is
  used on its own or a path cannot be resolved, including in an `Exists`
  condition. An item transform counts as every file with its literal
  ending (`%(Name).dll`). A computed file name without a known ending can
  require the full check.

The check also looks for relative paths with a directory component inside
`Exec` arguments, the first argument of `System.IO.File` calls and `Exists`,
and transforms such as `@(D->'../../docs/%(N).md')` in task parameters.
It treats the metadata in this example as a wildcard in the file name.

Since 0.15.0, task parameters also follow simple property references
such as `../../eng/report/$(Script).py`, including indirect definitions.
The check considers alternative definitions without evaluating their
conditions. Excessive expansion forces a full run. For `Exec`, the check
decodes [MSBuild escapes](https://learn.microsoft.com/visualstudio/msbuild/how-to-escape-special-characters-in-msbuild)
once before separating arguments. For example, `%22` can quote a path
and `%2F` can separate directories. These rules also apply when the
release check recomputes a partial change.

This is a static check. It cannot follow arbitrary shell expansion, execute
MSBuild functions or inspect programs invoked by a task. Keep paths read
that way outside the declared documentation patterns.

Since 0.13.0, new content of an existing image (`.png`, `.svg`, `.jpg`,
`.jpeg`, `.gif`, `.ico`, `.webp`) below a declared path such as `assets/**`
can count as documentation when the only reference is a plain `<None Include="..."
Pack="true" />` with optional `PackagePath` and `Visible` attributes.
The gate still checks other references, including embedded resources,
task inputs and uses of `@(None)`. Project directories and symbolic links
stay protected. Adding, removing or renaming a packed image is `full`.

A new release candidate runs its own product tests even after a `docs`
change. Scheduled CI and pushes to `main` where the CI has that trigger
also run the full checks.

```json
{
  "schemaVersion": 1,
  "documentation": ["docs/**", "assets/**", "CHANGELOG.md", "CONTRIBUTING.md"]
}
```

A required check whose workflow is skipped by a path filter stays pending and
blocks the pull request, so filter jobs inside the workflow. In this example
the gate allows only the jobs in `skippable` to skip a `docs` change.
Checks of the documents themselves, such as the decision records or the
architecture document, stay out of `skippable`.

```yaml
name: CI

# WHY: Marking ready needs a run without a push. Returning to draft must
# enter the same concurrency group to request cancellation.
# https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request
on:
  pull_request:
    types: [opened, reopened, synchronize, ready_for_review, converted_to_draft]
  push:
    branches:
      - main

permissions:
  contents: read

# WHY: The merge ref stays stable across draft transitions. Other runs need
# separate groups because even a pending run on main can be replaced.
# https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#github-context
# https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency
concurrency:
  group: ${{ github.workflow }}-${{ github.event_name == 'pull_request' && github.ref || github.run_id }}
  cancel-in-progress: true

jobs:
  scope:
    # WHY: Skip only known drafts. The gate must still evaluate failed dependencies
    # on ready runs, so override implicit success() without keeping cancelled runs alive.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/expressions#status-check-functions
    if: &run-ci ${{ !cancelled() && github.event.pull_request.draft != true }}
    uses: doka-labs/workflows/.github/workflows/change-scope.yml@<commit-sha> # v<version>

  decision-records:
    if: *run-ci
    uses: doka-labs/workflows/.github/workflows/decision-records.yml@<commit-sha> # v<version>

  architecture-document:
    if: *run-ci
    uses: doka-labs/workflows/.github/workflows/architecture-document.yml@<commit-sha> # v<version>
    with:
      solution: Doka.Example.slnx

  style:
    needs: scope
    if: needs.scope.outputs.scope == 'full'
    uses: doka-labs/workflows/.github/workflows/code-style.yml@<commit-sha> # v<version>
    with:
      solution: Doka.Example.slnx

  build:
    needs: scope
    if: needs.scope.outputs.scope == 'full'
    runs-on: ubuntu-26.04
    outputs:
      version: ${{ steps.pack.outputs.version }}
    steps:
      - id: pack
        run: echo "The repository's restore, test and pack steps upload the packages artifact."

  packages:
    needs: [scope, build]
    if: needs.scope.outputs.scope == 'full'
    permissions:
      contents: read
      actions: read
    uses: doka-labs/workflows/.github/workflows/package-check.yml@<commit-sha> # v<version>
    with:
      version: ${{ needs.build.outputs.version }}
      packages-artifact: packages

  required:
    needs: [scope, decision-records, architecture-document, style, build, packages]
    if: *run-ci
    uses: doka-labs/workflows/.github/workflows/required-gate.yml@<commit-sha> # v<version>
    with:
      results: ${{ toJSON(needs) }}
      scope: ${{ needs.scope.outputs.scope }}
      skippable: '["style", "build", "packages"]'

  attest:
    needs: required
    # WHY: Allow scoped skips upstream, but never sign a skipped gate or a cancelled run.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#needs-context
    if: ${{ !cancelled() && github.event_name == 'pull_request' && needs.required.result == 'success' }}
    permissions:
      contents: read
      actions: read
      id-token: write
      attestations: write
    uses: doka-labs/workflows/.github/workflows/release-pr-attestation.yml@<commit-sha> # v<version>
```

The required check is then `required / Required`. `release-pr-attestation.yml`
runs after a successful gate on a ready pull request. It recomputes the scope and
attests the tested merge tree and its base tree. It signs
[v1](../predicates/pr-qualification-v1.md) for `docs` and `full`, and
[v2](../predicates/pr-qualification-v2.md) only for `reduced`.

### How a release finds the qualifying pull requests

The release and local tag checks start at the candidate commit. They
verify the signed qualifications for its tree, repository, release line
and calling workflow across both predicate versions. They follow Git's
[first-parent history](https://git-scm.com/docs/git-rev-list#Documentation/git-rev-list.txt---first-parent).
At each step the closest signed `baseSha` strictly behind the current
commit wins. The commit must have the signed `baseTree`, even for a
`full` qualification. A side branch, the current commit and its
descendants cannot supply the base.

GitHub tests a [temporary merge commit](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request).
Its tree must match the released content. Its SHA can differ after a
[merge, squash or rebase](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/about-merge-methods-on-github).
A rebase can put multiple commits between the base and the final tree.
The checks follow the signed base across those commits.

For example, A has a full qualification and B adds a report. A revert
PR tests the tree of A again, with B as its base. While the line is at B,
the check follows B to A. The revert cannot qualify A because B is ahead
of A. After the revert merges as C, the check follows C to B to A even
though C and A have the same tree.

For the selected base, only the highest signed
[attempt of each run](https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#github-context)
counts. All those proofs must agree on scope and base tree and each
must include every required gate. After these checks, the smallest run
ID identifies one equivalent witness for the release record. Run IDs
never determine ancestry or which gates pass.

Both checks recompute every `docs` or `reduced` diff against its signed
base tree. The candidate's policy applies throughout because policy
changes require a full run. The two dashboard settings files come from
the trees under comparison. Missing or inconsistent evidence stops the
check without retrying a more distant base. The chain must reach `full`
within 50 visits including the full one. A new candidate still needs
its own tests, packages and any configured reports.

The attestation takes the base line and the gates from the policy on `main`,
so a pull request cannot drop the gates it is held to. The pull request that
adds the first policy of a repository is the one exception: while `main` has
no `.github/release-policy.json`, a pull request into `main` is attested with
the policy of its checkout.

## Reduced checks

Since 0.15.0 a repository can declare a small set of Python files that need
their own checks but cannot affect its product tests or packages. Update the
pins of `change-scope.yml`, `required-gate.yml`, `release-pr-attestation.yml`
and `release-qualification.yml` together with the caller and policy. Older
readers reject the extra field. The pull request introducing the policy
itself runs `full`.

```json
{
  "schemaVersion": 1,
  "documentation": ["docs/**", "README.md", "SUPPORT.md"],
  "reduced": ["eng/external-testers/report/*.py"]
}
```

Keep the policy in a regular file of at most 1 MiB with unique JSON keys.
Use a nonempty list of distinct relative paths. Each names a Python file
in a literal subdirectory or ends in `/*.py` for the Python files directly
in that directory. Literal components start with an ASCII letter, digit
or underscore and may also contain dots and hyphens after that. No root
patterns, recursive globs, absolute paths or `..` segments.

In this example a new report module qualifies, but neither a
nested module nor a JSON file of expected deviations does. Keep any script
used by a skipped job outside these paths. The project and MSBuild checks
above still apply, but they cannot detect arbitrary runtime dependencies.

Opting in also allows edits to report titles and order in
`.github/quality-dashboard.json` when all report ID and asset pairs and all
other settings stay the same. Adding or removing that file, changing hosts,
changing the reports to publish or reformatting the file alone requires `full`.

The whole pull request determines the result. Documentation alone stays
`docs`. At least one eligible change, alone or with documentation, selects
`reduced`. Any other path forces `full`, including either side of a rename.
A policy or workflow change always requires `full`.

Keep the other jobs and the `run-ci` anchor in the same CI file as above.
Add the two [local reusable workflows](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_iduses)
and replace `required`.

```yaml
  python:
    needs: scope
    if: needs.scope.outputs.scope == 'reduced' || needs.scope.outputs.scope == 'full'
    uses: $/.github/workflows/python-checks.yml

  conformance:
    needs: scope
    if: needs.scope.outputs.scope == 'reduced' || needs.scope.outputs.scope == 'full'
    uses: $/.github/workflows/conformance.yml

  required:
    needs: [scope, decision-records, architecture-document, style, build, packages, python]
    if: *run-ci
    uses: doka-labs/workflows/.github/workflows/required-gate.yml@<commit-sha> # v<version>
    with:
      results: ${{ toJSON(needs) }}
      scope: ${{ needs.scope.outputs.scope }}
      skippable: '["style", "build", "packages", "python"]'
      reduced-skippable: '["style", "build", "packages"]'
```

| Scope | Allowed skips among the gate's direct dependencies |
|---|---|
| `docs` | Jobs in `skippable` |
| `reduced` | Jobs in `reduced-skippable` only, a subset of `skippable` |
| `full` | None |

Both lists default to `[]`. Every listed job must appear in `required.needs`.
A failed or cancelled dependency always fails the gate. GitHub includes
[only direct dependencies in `needs`](https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#needs-context),
so the gate cannot check a job omitted from both the lists and its dependencies.

Here Python must pass for both `reduced` and `full`. Conformance runs in
parallel as an advisory check. A change to an external tester can fail that
job without blocking the gate or PR attestation. Keep it out of both skip
lists and `required.needs`. The release candidate requires its own successful
report run before qualification.
