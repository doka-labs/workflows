# Documentation

How to call, adopt and release the reusable workflows of this repository, what
each workflow and tool does, and how they work together.

## How-to guides

| Document | Purpose |
| --- | --- |
| [Adopt the workflows in an existing repository](guides/adopt-the-workflows.md) | Move a repository with its own checks to these workflows with one pull request. |
| [Release this repository](guides/release-this-repository.md) | Publish a version of the workflows as a signed tag and an immutable release. |

## Reference

| Document | Purpose |
| --- | --- |
| [Pull requests](workflows/pull-requests.md) | How a repository selects full, reduced or documentation checks. |
| [Releases](workflows/releases.md) | The workflows of a release run, from the preflight to the publication, the site and the quality dashboard. |
| [Release lines](workflows/release-lines.md) | The release policy and the workflows that check, schedule and guard the release lines, and the coverage gate. |
| [Repository checks](workflows/repository-checks.md) | The dependency audit, the workflow lint and the dependency review. |
| [Tools and self check](reference/tools.md) | The Python tools behind the workflows and the checks this repository runs on itself. |
| [Pull request qualification v1](predicates/pr-qualification-v1.md) | The tested merge tree for full and documentation checks. |
| [Pull request qualification v2](predicates/pr-qualification-v2.md) | The tested merge tree for reduced checks. |
| [Release line snapshot predicate](predicates/release-line-snapshot-v1.md) | The attestation of the release lines a qualification saw. |
| [Release qualification predicate](predicates/release-qualification-v1.md) | The attestation of a qualified release candidate. |
| [Release admission predicate](predicates/release-admission-v1.md) | The attestation that admits a candidate to publication. |

## Explanation

| Document | Purpose |
| --- | --- |
| [Overview](overview.md) | How the workflows fit together, what each may write and what happens when a step fails. |
