# Adopt the workflows in an existing repository

A repository that already has its own checks moves to these workflows with
one pull request into `main`. That pull request adds the calling workflows,
all pinned to the same commit, `.github/release-policy.json`,
`.github/coverage-policy.json`, `.github/dependabot-template.yml` with the
generated `.github/dependabot.yml`, and removes the tooling the workflows
replace.

While `main` has no `.github/release-policy.json`, the checks of that pull
request use the policy of its checkout:

- `release-policy-check.yml` accepts the pull request only into `main`.
- `coverage-gate.yml` holds it to the thresholds of its own
  `.github/coverage-policy.json`, because the base branch declares none.
- `release-pr-attestation.yml` attests its merge tree with the gates of its
  own policy, so the merge of this pull request can be released.

From the merge on, every pull request is held to the policy on `main`.

Change these repository settings before the pull request is merged; the
checks cannot change them:

- The ruleset of `main` requires the checks the new CI produces, for example
  `required / Required` and `dependency-review / Review`. With the previous
  names the pull request can never become mergeable, and with the new names
  open pull requests that still run the previous CI cannot.
- GitHub Pages uses GitHub Actions as its source before the first release
  ([`api-reference.yml`](../workflows/releases.md#api-referenceyml)).
- The languages of the CodeQL default setup match the files that remain; an
  analysis for a language without source files fails.

Other release lines adopt the workflows after `main`, each with its own pull
request: their checks read the lines and the gates from the policy on `main`.

Every line pins its own version of these workflows. A version that changes
the schema of the release policy is the exception: `main` carries one policy
for all lines, and the tools validate it strictly, so update the pin on every
active line together with the policy. Until a line is updated, its scheduled
maintenance and audit runs fail; a release of that line is not affected when
its pull request updates the pin.

## Deferring product CI for drafts

1. On the existing pin (v0.15.1 supports this), migrate [CI](../workflows/pull-requests.md#draft-pull-requests)
   and [Dependency Review](../workflows/repository-checks.md) together. Preserve
   schedules, dispatch, permissions, assignment and existing job names. Keep
   the draft guard **on the calling jobs**. Check independent jobs and any
   conditions that override the normal dependency chain. The workflow change
   itself requires a full run when ready.
2. Verify the transitions below before rollout. Update open PRs and each
   active line before moving its pins to v0.16.0. An old caller that still
   requests a draft signature will fail preparation. No new policy, token,
   ruleset or release trigger is needed. To roll back, restore a compatible
   pin before removing the guards and event lists together. Check open PRs
   again with a fresh ready run.

### Verify the merge rules on GitHub

Use an isolated pilot with the same strict base rule, GitHub Actions app
binding and [reusable check names](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/troubleshooting-rules)
`required / Required` and `dependency-review / Review`. Exclude duplicate
names from other workflows. Use pinned cross-repository calls, a user
without bypass and a ready PR that can merge after both jobs pass.
Control unrelated review and scanning requirements.

- Open, push to and reopen a draft on a fresh SHA. Expect only short caller
  names for skipped calls. Confirm both full names are absent. A matching
  [skipped check can satisfy a rule](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks).
- Mark ready without pushing. Delay each job in turn and check the merge
  decision before registration, during both runs and after each result.
  Repeat with auto-merge where enabled. Fail scope, a required dependency
  and review independently. Test an unexpected skip and manual cancellation.
- After success, convert to draft and back on the same SHA, immediately and
  after the draft runs settle. Fail each check in turn. Repeat during matrix,
  gate and signing jobs, with rapid pushes and with re-runs of old events.
  Record which runs actually cancel each other and verify [recovery after
  rapid transitions](../workflows/pull-requests.md#rapid-transitions-and-cancellation).
  Verify that changing the base or resolving conflicts checks the new tree.
- Compare two fork PRs. Record whether each supplies the number, draft flag
  and base SHA. Check that [missing PR data](../workflows/pull-requests.md#missing-pull-request-data)
  cannot group unrelated reviews together or produce a signature.

Record timestamps, events, pins, base and merge tree, runs, attempts, suites,
app IDs and [all check runs](https://docs.github.com/en/rest/checks/runs#list-check-runs-for-a-git-reference)
on both head and test merge commits. Record the actual merge blockers too.
GitHub documents [which checks count](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks),
but gives no atomic switch guarantee for both workflows on an unchanged SHA.
Stop rollout if a skipped check can admit an untested change or the order
remains unclear.

Check signing separately, including [forks and Dependabot](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request).
Where `attest / Attest` is optional, a merge can precede signing. A release
still requires [matching evidence](../workflows/pull-requests.md#how-a-release-finds-the-qualifying-pull-requests)
and full candidate checks. Draft releases used for staging are unaffected.
