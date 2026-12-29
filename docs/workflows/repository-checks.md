# Repository checks

## `dependency-audit.yml`

Audits every .NET project file of the calling repository (all `*.csproj`
outside `bin`, `obj`, `artifacts` and hidden directories, including projects
that are not part of a solution) for known direct and transitive
vulnerabilities. It restores with NuGet audit warnings as errors, lists
vulnerable packages as JSON and validates the listing before it reports a clean
result. The NuGet HTTP cache stays outside the uploaded evidence.

| Input | Default | Purpose |
| --- | --- | --- |
| `runs-on` | `ubuntu-26.04` | Runner label |
| `locked-mode` | `true` | Restore with `--locked-mode` |
| `retention-days` | `0` | Retention of the evidence artifact; `0` uses the repository or organization setting |

Caller:

```yaml
name: Dependency Audit

on:
  schedule:
    - cron: "35 4 * * *"
  workflow_dispatch:

permissions:
  contents: read

jobs:
  dependency-audit:
    uses: doka-labs/workflows/.github/workflows/dependency-audit.yml@<commit-sha> # v<version>
```

The tool lives in `tools/dependency_audit/`.

## `workflow-lint.yml`

Lints the calling repository's workflows and shell scripts: actionlint 1.7.12
(checksum-verified), zizmor 1.33.1 (installed with `pip --require-hashes` from
`tools/workflow_lint/zizmor-requirements.txt`, run `--offline`), and shellcheck
from the runner image for every tracked `*.sh`. actionlint reads the caller's
own `.github/actionlint.yaml`; a caller that uses `ubuntu-26.04`, the
`job.workflow_*` context, `concurrency.queue` or `uses: $/...` needs the same
entries as this repository's `.github/actionlint.yaml`.
Use a Linux x64 runner for the pinned actionlint binary and zizmor wheel.

```yaml
jobs:
  workflow-lint:
    uses: doka-labs/workflows/.github/workflows/workflow-lint.yml@<commit-sha> # v<version>
```

## `dependency-review.yml`

Reviews the dependency delta of a pull request with
`actions/dependency-review-action`. Fails on advisories at or above
`fail-on-severity` and on licenses outside `allow-licenses`. Packages listed in
`license-exceptions` or `additional-license-exceptions` are exempt from the
license check only at their exact reviewed versions; that check lives in
`tools/dependency_review/`.

| Input | Default | Purpose |
| --- | --- | --- |
| `runs-on` | `ubuntu-26.04` | Runner label |
| `fail-on-severity` | `high` | Lowest failing advisory severity |
| `allow-licenses` | Apache-2.0, BSD-2-Clause, BSD-3-Clause, CC0-1.0, ISC, MIT, MIT-0, PostgreSQL, Unlicense | Allowed SPDX identifiers |
| `license-exceptions` | `pkg:nuget/Microsoft.Data.SqlClient.SNI.runtime@6.0.3`, `pkg:nuget/Microsoft.Identity.Client.NativeInterop@0.20.6`, `pkg:nuget/SQLite@3.53.4` | Reviewed packages, comma-separated; a value replaces the default list |
| `additional-license-exceptions` | empty | Reviewed packages of the calling repository, in addition to `license-exceptions` |

An entry is `pkg:nuget/Name@version` or `pkg:pypi/name@version`. Python names
use the [normalized](https://peps.python.org/pep-0503/#normalized-names)
spelling, for example `typing-extensions`. The check fails for an entry without
a version, with another package type, or when both inputs together name two
versions of one package. Both lists are validated even when the dependency
comparison contains none of the listed packages. Use a valid package name
and a single literal version, never a range or wildcard. The check compares
the version as written, so `1.0` does not approve `1.0.0`.

A repository keeps the default list and adds its own reviewed packages
by adding this input to the guarded caller below:

```yaml
    with:
      # Reviewed: MIT; two source files are under MPL-2.0. Used only in a test container.
      additional-license-exceptions: pkg:pypi/lark@1.3.1
```

Caller with the defaults:

```yaml
name: Dependency Review

on:
  pull_request:
    types: [opened, reopened, synchronize, ready_for_review, converted_to_draft]

permissions:
  contents: read

# WHY: Without a PR number, use the merge ref so unrelated reviews do not
# share an empty suffix and cancel one another.
# https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#github-context
concurrency:
  group: ${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}
  cancel-in-progress: true

jobs:
  dependency-review:
    # WHY: Skip only known drafts. Missing event data must not silently waive review.
    # Ready starts a fresh review even without a push.
    # https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request
    if: github.event.pull_request.draft != true
    uses: doka-labs/workflows/.github/workflows/dependency-review.yml@<commit-sha> # v<version>
```

The check reported to GitHub is named `<caller job> / Review`, for example
`dependency-review / Review`. Required status checks in branch rulesets must
use that name. Adopt both [draft guards](pull-requests.md#draft-pull-requests)
together and keep the check inside the reusable workflow unconditional.
