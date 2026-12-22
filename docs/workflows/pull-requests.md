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

## Documentation-only changes

`change-scope.yml` classifies a pull request by `git diff` between its base
and the tested merge commit. `.github/change-scope.json` is the repository's
contract: the paths it lists are declared independent of every build, test and
package. A change is `docs` only when every changed path is declared there and
the checks below find no dependency; every other change and every other event
is `full`. Tests check the packages, not the documents: a test or tool of the
repository must not read a declared path, and the workflow does not search
source text for one that does. Never documentation, whatever the policy lists:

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

A test that reads a document after all cannot publish anything untested:
every release run runs every gate again, and so does every `full` CI run: the
next pull request that changes code, a scheduled run, and a run on a push to
`main` where the CI has that trigger, as in the example below.

```json
{
  "schemaVersion": 1,
  "documentation": ["docs/**", "assets/**", "CHANGELOG.md", "CONTRIBUTING.md"]
}
```

A required check whose workflow is skipped by a path filter stays pending and
blocks the pull request, so the CI workflow always starts; its heavy jobs are
skipped for `docs` and `required-gate.yml` is the required check. The gate
passes when every needed job succeeded, or was skipped for a `docs` change and
is listed in `skippable`. A job that checks the documents themselves, such as
the decision records or the architecture document, stays out of `skippable`.

```yaml
name: CI

on:
  pull_request:
  push:
    branches:
      - main

permissions:
  contents: read

jobs:
  scope:
    uses: doka-labs/workflows/.github/workflows/change-scope.yml@<commit-sha> # v<version>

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
    needs: [scope, style, build, packages]
    if: always()
    uses: doka-labs/workflows/.github/workflows/required-gate.yml@<commit-sha> # v<version>
    with:
      results: ${{ toJSON(needs) }}
      scope: ${{ needs.scope.outputs.scope }}
      skippable: '["style", "build", "packages"]'

  attest:
    needs: required
    # WHY: Without always(), the jobs skipped for a docs change would skip this job too.
    if: always() && github.event_name == 'pull_request' && needs.required.result == 'success'
    permissions:
      contents: read
      actions: read
      id-token: write
      attestations: write
    uses: doka-labs/workflows/.github/workflows/release-pr-attestation.yml@<commit-sha> # v<version>
```

The required check is then `required / Required`. `release-pr-attestation.yml`
runs after the gate on every pull request, also a `docs` one, and attests the
scope with the tree of the base commit. The release qualification
accepts a `docs` attestation only by walking back through those base trees to
a `full` one of the same workflow and line, recomputing every step with
`git diff` and the candidate's policy; the release run itself runs every gate
again.

The attestation takes the base line and the gates from the policy on `main`,
so a pull request cannot drop the gates it is held to. The pull request that
adds the first policy of a repository is the one exception: while `main` has
no `.github/release-policy.json`, a pull request into `main` is attested with
the policy of its checkout.
