# Quality checks for Flat Packager

## Evidence for a change

Start with the issue's acceptance criteria. For a defect, demonstrate the
failure on the base revision and add a regression test that passes on the
fix. For a feature, check the intended use, an error case and interaction
with existing defaults. For documentation, verify links, examples and the
behaviour they describe. Explain any skipped or unavailable checks.

| Area | Evidence to collect when affected |
| --- | --- |
| Archives | Verify and restore generated archives. Compare bytes, tree shape, modes and symlink targets where supported. Exercise v1, v2, gzip and released-writer fixtures. |
| Failures | Test invalid paths, corrupt records, interrupted writes and existing output. Check that failures preserve user data and report the affected path safely. |
| Selection and privacy | Check tracked and walked inputs, ignores, include and exclude patterns and both output formats. Use synthetic markers for privacy tests. Inspect metadata and diagnostics. |
| Performance | Exercise large files and trees. Record comparable input sizes, time and peak memory for performance claims. Keep v2 file handling bounded. |
| Compatibility | Check public names, CLI help and exit status, supported Python versions, platform-specific paths and the [archive policy](FORMAT.md#8-versioning-policy). |
| Packaging | Build and validate both distributions. Exercise the installed entry points in a clean environment outside the checkout. |

Keep [golden fixtures](../tests/fixtures/archives/README.md) immutable.
Investigate a mismatch instead of regenerating expected data. Protect
lossless archive behaviour separately from one-way Markdown output.

## Local checks

Use a fresh virtual environment inside each worktree. With Python 3.12 and
a POSIX shell, run the following from the root.

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python3 -m pip install -e ".[dev]"
make test
make lint
make coverage
make release-check
```

Use the lint versions in [CI](../.github/workflows/ci.yml) if working on
an older revision without linters in the dev extra. Run focused tests
during development, then run the full suite, lint and branch coverage for
code changes. Include release checks for packaging, dependency and CI
changes and before a release. Build in a clean worktree so old distributions
cannot affect the result. The release checks do not publish packages.

The coverage floor lives in [pyproject.toml](../pyproject.toml). Investigate
uncovered branches in the diff even when the total passes. Never lower the
floor, reduce the platform matrix or disable a check to unblock a PR.

## Merge checklist

- [ ] The PR links its issue or describes the authorised maintenance request.
      Acceptance criteria have evidence and the diff stays in scope.
- [ ] User-visible changes have documentation and a changelog entry.
- [ ] A fresh reviewer passed the current base and head. No blocker or
      required change remains. Record any deferred suggestions.
- [ ] The branch is up to date. All ten platform tests, Coverage, Build
      package and Lint and type-check from GitHub Actions succeeded. Check
      provider and revision. A skipped review is not an independent pass.
- [ ] All review feedback has been checked, with no unresolved threads,
      pending changes requested or merge conflicts.
- [ ] The [current authority level](AGENT_WORKFLOW.md#authority-and-risk)
      permits the proposed action. At Level 1 hand off to the maintainer.
