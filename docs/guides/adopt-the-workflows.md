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
