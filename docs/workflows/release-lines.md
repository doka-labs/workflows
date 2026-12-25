# Release lines

A product repository describes its release lines, toolchain rules, scheduled
workloads and qualification gates in `.github/release-policy.json`;
`examples/release-policy.json` shows every required field. The tools in
`tools/release_lines/` validate it strictly: exactly the documented fields, no
duplicate keys, a regular file of at most 1 MiB, and `repository` equal to the
repository of the run.

`release.metadata` names the `authors` (a list, in nuspec order), the
`license` (`{"type": "expression", "value": "<SPDX expression>"}` or
`{"type": "file", "value": "<path in the package>"}`) and the `projectUrl`
every release package must carry; the package check compares each package's
nuspec with them. The optional `packageLicenses` is a nonempty map keyed by
exact IDs from `release.packages`. Each entry replaces the default license
for one package. Every other package still needs the default. For example,
the following fields in `release.metadata` cover a package with third-party data.

```json
{
  "license": {"type": "expression", "value": "MIT"},
  "packageLicenses": {
    "Example.Data": {"type": "expression", "value": "MIT AND Unicode-3.0"}
  }
}
```

The policy accepts flat expressions with `AND`, `OR` and `WITH` or a relative
file path. Each primary package must have exactly one matching
[`license` element](https://learn.microsoft.com/nuget/reference/nuspec#license).
A license file must be in that same package. `packageLicenses` requires
workflows 0.13.0 or later: update the workflow and publication action pins
before adding it, as older readers reject it.

`release.packageRules` states for `tags`, `description`,
`rootLicense` and `xmlDocumentation` whether the package check requires tags,
an own description (not the SDK's `Package Description`), `LICENSE` at the
package root and an XML documentation file next to every assembly under
`lib/`; each rule is `true` or `false`, none has a default.

The toolchain section has two package lists. Packages in `frameworkPackages`
must belong to the line's framework major (EF Core of a major runs only on .NET
of that major); `majorCeilingPackages` only keeps Dependabot below the next
major, for packages a line may deliberately use at a lower major, such as a
security minimum of `System.Security.Cryptography.Pkcs` 9.0.21 on a .NET 10
line.

`.github/dependabot.yml` is generated from `.github/dependabot-template.yml`
(one entry per ecosystem and directory, without `target-branch`) and the active
lines: every entry once per active line, the SDK without major updates, and the
framework and ceiling packages below the line's next major. The template may
carry its own ignore rule whose `dependency-name` can match a framework or
ceiling package, also through a `*` wildcard on either side, only when the
rule lists nothing but the update types `version-update:semver-minor` and
`version-update:semver-patch` as a block list. That serves a repository that
admits the patches of a reviewed range through its own tests; version ranges
and the ceiling of the next major stay the generator's. The tools carry no
YAML parser, so the ignore rules of the `dotnet-sdk` and `nuget` entries are
accepted in one form only: each rule starts with `- dependency-name: <name>`,
the name plain or quoted, its other keys follow indented below it, and a
comment stands on its own line. A pull request that
changes the lines needs no local tool: `release-policy-check.yml` fails while
the file differs and writes the expected file to its job summary, to be
committed as it is. The same output comes from

```sh
python3 -E -s -m tools.release_lines render-dependabot --root <product-repository> > <product-repository>/.github/dependabot.yml
```

in a checkout of this repository at the version `main` of the product
repository pins.

## `release-policy-check.yml`

Validates the policy, checks that the toolchain of the checkout fits its line,
and compares `.github/dependabot.yml` with the generated file; on a difference
the expected file is written to the job summary. On pull requests the line is
the base branch, which must be a registered line of the policy on `main`. Call
it from the repository's CI:

```yaml
jobs:
  release-policy:
    uses: doka-labs/workflows/.github/workflows/release-policy-check.yml@<commit-sha> # v<version>
```

## `release-lines-coordinator.yml`

GitHub runs schedules only on the default branch. A short scheduled workflow
on `main` calls the coordinator with one workload id from the policy. The
coordinator reads the policy from the current head of protected `main`,
dispatches the workload's workflow on every other active line at that line's
protected head, and verifies each dispatched run: identity, correlation title,
and jobs (every job in `requiredJobs` present and successful, matrix rows
matched as `<job> (...)`; every other job successful or skipped; no job
failed, cancelled or timed out). A failing line never hides the result of
another. The report is kept as an artifact.

Child workflows run concurrently. The coordinator serializes its REST calls,
caps its own requests at 480 per rolling hour, and honors GitHub's backoff
headers. See [GitHub's REST API limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api).

```yaml
name: Release Lines

on:
  schedule:
    - cron: "35 4 * * *"
  workflow_dispatch:

permissions:
  contents: read

jobs:
  audit:
    permissions:
      contents: read
      actions: write
    uses: doka-labs/workflows/.github/workflows/release-lines-coordinator.yml@<commit-sha> # v<version>
    with:
      workload: audit
```

`timeoutMinutes` of a workload is capped at 330 because the coordinator waits
inside one hosted job, which GitHub ends after 6 hours.

## `release-line-guard.yml`

The first job of every workload workflow. A run dispatched by the coordinator
proceeds only on an active line other than `main`, at the exact commit the
coordinator resolved. A scheduled run on `main` proceeds only while `main` is an
active line. Pull requests, pushes and manual runs proceed unrestricted. The
workload workflow declares the dispatch inputs and the run name the
coordinator checks:

```yaml
name: Dependency Audit
run-name: ${{ inputs.maintenance && format('maintenance {0}', inputs.schedule-correlation) || 'Dependency Audit' }}

on:
  schedule:
    - cron: "35 4 * * *"
  workflow_dispatch:
    inputs:
      maintenance:
        type: boolean
        default: false
      schedule-correlation:
        type: string
        default: ""
      schedule-source-sha:
        type: string
        default: ""

permissions:
  contents: read

jobs:
  guard:
    uses: doka-labs/workflows/.github/workflows/release-line-guard.yml@<commit-sha> # v<version>
    with:
      maintenance: ${{ inputs.maintenance || false }}
      schedule-correlation: ${{ inputs.schedule-correlation || '' }}
      schedule-source-sha: ${{ inputs.schedule-source-sha || '' }}

  dependency-audit:
    needs: guard
    if: needs.guard.outputs.proceed == 'true'
    uses: doka-labs/workflows/.github/workflows/dependency-audit.yml@<commit-sha> # v<version>
```

## `coverage-gate.yml`

Merges the Cobertura reports of the run (line by line across test projects)
and enforces `.github/coverage-policy.json`: minimum line and branch percent
per assembly and per critical class, a branch floor of `null` for a
branch-free surface, optional maximum report age, no empty report, and a
threshold with executed lines for every package in `release.packages`.

```json
{
  "schemaVersion": 1,
  "evidenceMaxAgeSeconds": null,
  "assemblies": [{"name": "Doka.Example", "minimumLinePercent": 90, "minimumBranchPercent": 80}],
  "criticalClasses": [],
  "patch": null,
  "regression": {"maximumLineDropPercentagePoints": 1, "maximumBranchDropPercentagePoints": 2}
}
```

Every field is required. `patch` and `regression` are `null`, which means the
value is only reported, or an object whose fields are all numbers, which
means the threshold holds: `patch` with `minimumLinePercent` and
`minimumBranchPercent` (above 0, at most 100) for the lines a pull request
adds, `regression` with `maximumLineDropPercentagePoints` and
`maximumBranchDropPercentagePoints` (0 to 100) against the previous release
of the line.

On a pull request the gate holds the change to the thresholds of its base
branch, so a change cannot lower the thresholds it is checked against:

- The entries (assemblies, critical classes) are the pull request's, so a
  change that adds a package or deletes a project passes its own check.
- For an existing assembly or critical class, the higher of the two numeric
  floors applies separately to lines and branches. A raise takes effect in
  the pull request. A reduction takes effect only after the merge. For
  example, raising a branch floor from 80 to 95 fails at 90 percent both
  before and after the merge. Lowering it from 95 to 80 still requires 95
  percent in the pull request.
- `evidenceMaxAgeSeconds` and `patch` still come from the base branch.
- If an assembly or a critical class has a branch floor of `null` on the
  base branch, set its first positive branch floor in the pull request that
  first measures branches, for example with the first branch in the code of
  a package or when updating the pin to include generated code. The gate
  applies that floor immediately and uses the higher line floor. A numeric
  floor without measured branches still fails.
- If the pull request removes the last branch of an assembly or a critical
  class, set its branch floor to `null` in the same pull request. The gate
  accepts it only when the reports measure no branch there. Even a fully
  covered branch contradicts `null`.
- An entry of the base branch that the pull request drops stays in force
  while the reports still measure its assembly or class, so the floor of
  existing code cannot be removed in the change it is checked on. Once the
  code is gone, the entry can go. Every package still in `release.packages`
  must have its own entry in the proposed policy. A retained entry cannot
  satisfy that requirement after the merge.
- The gate checks a first policy or a new entry against its own floors.
  Reviewers decide whether those floors are high enough.
- The base branch must be protected.

The gate writes `coverage-evidence.json` and uploads it as the artifact named
by its output `evidence-artifact`: the identity of the measured commit and
run, the digest of every report, the policy it enforced, every measured line
of the policy's assemblies and one finding per assembly and critical class.
`measurement.criticalClasses` names the rule that assigns generated classes to
a critical class; evidence without it, written before 0.12.0, counted only the
lines under the class's own name and stays valid for historical releases.
Qualification requires the rule for the current candidate, even when the
policy lists no critical classes.
A failed gate uploads its evidence too; an invalid report or policy writes
none. Sources that are not regular files of the measured commit keep their
lines without the path the runner reported. In a release run, pass the
candidate version as `release-version`.

The gate reads every file named `*.cobertura.xml`, or with a numeric
timestamp before `.xml` as coverlet.MTP writes it, in the artifacts that match
`reports-pattern`. The coverage tools of the Doka repositories write
different reports, so the thresholds and class names of a policy hold for one
tool only:

| Tool | Runner | Report file name, measured | Nested class | Branches of the probe |
| --- | --- | --- | --- | --- |
| coverlet.collector | VSTest | `coverage.cobertura.xml` | `Probe.Lib.Calc/Nested` | 4/8 |
| coverlet.MTP | Microsoft Testing Platform | `coverage.cobertura.261126103325198.xml`, with `--coverlet-file-prefix integration-mariadb` `integration-mariadb.coverage.cobertura.261126132205055.xml` | `Probe.Lib.Calc/Nested` | 4/8 |
| Microsoft.CodeCoverage (`Format=cobertura`) | VSTest | `runner_host_2026-11-26.11_33_22.cobertura.xml` | `Probe.Lib.Calc.Nested` | 2/6 |

- A critical class counts its own lines and those of the classes that the
  compiler generates from its async methods and iterators, for example
  `Probe.Lib.Calc/<LaterAsync>d__2`. Nested classes of the source, such as
  `Probe.Lib.Calc/Nested`, are separate and need their own entry.
- A change of the coverage tool can change the measured branches. Check the
  thresholds against a report of the new tool in the same pull request.
- Coverage resolves file names against their report source roots and maps
  files below the checkout to repository-relative paths. For reports from
  other workspaces, set `source-checkout-roots` to the producer checkout
  paths, one per line. Unknown absolute paths retain their full identity.

The reports under `tools/coverage/tests/data` show each tool's output for the
same probe library, `Probe.Lib`, measured with the versions listed there.
