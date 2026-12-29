# Tools and self check

## Tools

Workflows that need more than a few lines of logic check out `tools/` from the
exact commit of the workflow itself (`job.workflow_repository` at
`job.workflow_sha`), so a caller's pin covers the code that runs. The tools use
the Python standard library. Node's built-in test runner checks the
history view, its exports and the report frame. Run both suites with
the following commands.

```sh
python3 -m unittest discover -s tools -p 'test_*.py' -t .
node --test tools/quality_dashboard/tests/*.test.mjs
```

## Self check

`self-check.yml` runs on every pull request and push to `main`. The lint
job checks the downloaded actionlint 1.7.12 against its published checksum.
Before checkout, the Tool Tests job uploads a text file containing the
commit SHA and run attempt, downloads it through
`$/.github/actions/download-artifact` and compares the bytes. Each attempt
uses its own artifact name so a rerun cannot reuse a previous upload.

The tool tests run on `ubuntu-26.04`. They include
`tools/repository_checks/`: every `actions/upload-artifact` step in this
repository must name individual text evidence files (`.json`, `.log`, `.trx`,
`.txt`, `.sql`, `.md`, `.xml`, `.csv`, `.sarif`), with no directories,
patterns or exclusions, and must not disable compression. Uploading whole tool
output directories carried the NuGet HTTP cache into audit evidence and, in
one repository, about 53 GB of uncompressed EF migration bundles into CI
evidence within 14 days.

Use plain or quoted single-line paths, or a literal block (`|`) with one file
per line. The check trims surrounding whitespace as the action does, including
inside quotes. Outside quotes a separated `#` starts a comment. At literal
content indentation it belongs to the path. A less indented comment ends
the block. The upload check rejects ambiguous forms such
as folded paths, double-quoted escapes and computed compression levels.
