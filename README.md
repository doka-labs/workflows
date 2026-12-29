# doka-labs/workflows

Reusable GitHub Actions workflows shared by the doka-labs repositories. Each
workflow is maintained once here; repositories call it by commit SHA and keep
their own inputs.

The documents under [docs/](docs/README.md) describe each workflow, the
tools and how to adopt them.

## Call a workflow

Pin the call to a full commit SHA and keep the version as a comment so
Dependabot can update it. Dependabot updates both the SHA and the comment of a
pinned call (for example `upload-sarif@9b325408... # v4.39.1` to
`@33d7b85d... # v4.39.3` in NestedSet pull request #34); it proposes versions
from this repository's tags, listed in `CHANGELOG.md`:

```yaml
jobs:
  dependency-review:
    uses: doka-labs/workflows/.github/workflows/dependency-review.yml@<commit-sha> # v<version>
```

For draft pull requests, migrate [both product callers](docs/guides/adopt-the-workflows.md#deferring-product-ci-for-drafts)
before pinning v0.16.0. The pin alone cannot start checks on Ready for review.

## Documentation

[docs/README.md](docs/README.md) lists every document: the guides for
adopting the workflows and for releasing this repository, one page for the
workflows of pull requests, releases, release lines and repository checks,
the tools, and the overview of how the workflows work together.

## Community and support

The organization-wide policies apply to this repository:

- [Support channels and safe diagnostic sharing](https://github.com/doka-labs/.github/blob/main/SUPPORT.md)
- [Contributing](https://github.com/doka-labs/.github/blob/main/CONTRIBUTING.md)
- [Code of Conduct](https://github.com/doka-labs/.github/blob/main/CODE_OF_CONDUCT.md)
- [Security policy and private vulnerability reporting](https://github.com/doka-labs/.github/blob/main/SECURITY.md)
- [Governance and responsibilities](https://github.com/doka-labs/.github/blob/main/GOVERNANCE.md)

## License

The workflows and tools are MIT-licensed. See [LICENSE](LICENSE). The
[Code of Conduct](https://github.com/doka-labs/.github/blob/main/CODE_OF_CONDUCT.md#attribution)
is separately licensed under
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
