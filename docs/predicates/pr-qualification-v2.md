# Predicate `pr-qualification-v2`

Predicate type:
`https://github.com/doka-labs/workflows/blob/main/docs/predicates/pr-qualification-v2.md`

Signed by `doka-labs/workflows/.github/workflows/release-pr-attestation.yml`
for a pull request whose recomputed scope is `reduced`. All protected
checks of the calling workflow must have succeeded. Advisory jobs do
not form part of that proof.

The subject and all fields follow [v1](pr-qualification-v1.md) with two
changes:

| Field | Type | Meaning |
|---|---|---|
| `schemaVersion` | integer | `2` |
| `scope` | string | `reduced`, computed from the base and tested merge commit by the [change classifier](../workflows/pull-requests.md#reduced-checks) |

This predicate alone never qualifies the product. The release checks
the signed `baseSha` and `baseTree` against the
[first-parent history](../workflows/pull-requests.md#how-a-release-finds-the-qualifying-pull-requests)
and follows the signed chain to a full v1
qualification of the same repository, release line and workflow.

This file is not changed after the first release of this repository that
contains it. A changed predicate gets a new file with a new version.
