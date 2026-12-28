# Predicate `release-qualification-v1`

Predicate type:
`https://github.com/doka-labs/workflows/blob/main/docs/predicates/release-qualification-v1.md`

Signed by `doka-labs/workflows/.github/workflows/release-qualification.yml`.
Subject: the `git-tree-<tree>.txt` file of the qualified commit.

| Field | Type | Meaning |
| --- | --- | --- |
| `schemaVersion` | integer | `1` |
| `repository`, `sourceRef`, `commit`, `tree`, `version` | string | the candidate |
| `snapshot` | object | the `release-line-snapshot-v1` predicate |
| `gates` | array | each gate: `name`, `kind`, `runId`, `attempt`; protected-check gates add `workflow` (the PR workflow whose attestation holds the gate), `pullRequest`, `tree` (the fully qualified tree) and `documentationTrees` (the documentation-only trees between it and the candidate, newest first); candidate-produced gates add `jobs` and `conclusion` |
| `gates[].qualificationSteps` | array | since 0.15.0, present on a protected check only when the chain includes a reduced change. All intermediate `{tree, scope}` pairs (`docs` or `reduced`), newest first, excluding the full tree. Without this field all intermediate trees are in `documentationTrees`. |
| `tests` | array | per test project: `assembly`, `project`, `passed`, `skipped`, `trx` (`file`, `sha256`; since 0.9.0 also `run`, the artifact the file comes from, and the `passed` and `skipped` results of the file) |
| `packageValidation` | array | per release package: `package` and the `project` that packs it with `EnablePackageValidation=true`; since 0.6.0 also `configuration`, `nupkg`, `sha256` (the validated archive) and `baselineVersion` |
| `evidence` | object | since 0.8.0, only for a repository with a quality dashboard: `coverage-evidence.json` and `quality-evidence.json`, each with the SHA-256 of the file the candidate publishes |
| `reports` | array | since 0.11.0, optional with evidence only. Each entry binds `id`, `asset` and the lowercase hexadecimal `sha256` of the original HTML bytes. The candidate copies the complete mapping. |
| `reportProducer` | object | since 0.11.0, present with `reports`. Strings `artifactId`, `digest` (ZIP SHA-256), `attempt` and `checkRunId` identify the upload within the signed workflow run. See [report delivery](../workflows/releases.md#repository-reports). |

A field is added to this predicate only when every reader treats its absence
as the earlier behavior: a qualification without `evidence` binds no evidence
files, one without the archive fields of `packageValidation` stays
publishable as it was. Such a field is listed above with the version that
introduced it. A change to the meaning or the type of an existing field gets
a new file with a new version.
