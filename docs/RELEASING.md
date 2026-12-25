# Releasing flat-packager

## Prepare the release PR

1. Compare the candidate with the previous release tag. Check the version
   in `pyproject.toml` and `src/flat_packager/__init__.py`. Move the changes
   into a dated section in [CHANGELOG.md](../CHANGELOG.md), leaving
   `## [Unreleased]` empty.
2. Check the upgrade instructions and prepare the GitHub release notes.
   For 0.7.1 use [these notes](releases/0.7.1.md).
3. Start with a clean worktree and a fresh development environment as
   described in [Quality checks](QUALITY.md#local-checks). Run `make test`,
   `make lint`, `make coverage` and `make release-check`. The last command
   builds both distributions in `dist/` and checks them with Twine.
4. Test each distribution in its own environment outside the checkout.
   The following POSIX shell example uses the two files just built.

   ```bash
   (
     set -eu
     unset PYTHONPATH
     for artifact in "$PWD"/dist/*.whl "$PWD"/dist/*.tar.gz; do
       smoke=$(mktemp -d)
       python3.12 -m venv "$smoke/env"
       "$smoke/env/bin/python" -m pip install --no-deps --no-cache-dir "$artifact"
       (
         cd "$smoke"
         env/bin/python -m pip check
         env/bin/python -m pip show flat-packager
         env/bin/python -c 'import flat_packager as fp; print(fp.__version__, fp.__file__)'
         mkdir source
         echo "flat-packager" > source/sample.txt
         env/bin/flat-pack source snapshot.txt.gz
         env/bin/flat-verify snapshot.txt.gz
         env/bin/flat-inspect snapshot.txt.gz --json
         env/bin/flat-unpack snapshot.txt.gz restored
         cmp source/sample.txt restored/sample.txt
       )
     done
   )
   ```

   Confirm the printed versions match the candidate and both imports come
   from the new environments. Run the tests from the unpacked source
   distribution with the test extra installed to check the bundled fixtures.
5. Record the results, compatibility checks and independent review of the
   release range in the PR. Check the final commit against the
   [merge checklist](QUALITY.md#merge-checklist). At Level 1, stop here
   with the PR open for the maintainer.

## Publish after maintainer approval

1. Confirm the changelog date and package version, merge the reviewed PR,
   and check CI on the resulting commit on `main`.
2. Tag that commit with the version prefixed by `v` (for example, `v0.7.1`).
3. Confirm PyPI trusted publishing is configured for:

   - Owner/repository: `tomanizer/flat-packager`
   - Workflow: `.github/workflows/publish.yml`
   - Environment: `pypi`
   - PyPI project: `flat-packager`

4. Publish the GitHub release with the reviewed notes. The
   [Publish workflow](../.github/workflows/publish.yml) rebuilds and checks
   the distributions. Verify the tag and commit before approving the
   `pypi` deployment. The environment's tag rules also apply to manual runs.
5. If this release writes something the golden archive fixtures don't cover yet
   (a new encoding, record type or format version), add fixtures made by it in a
   follow-up PR: add its variants to `scripts/make_golden_archives.sh`, run
   `scripts/make_golden_archives.sh X.Y.Z`, and update the table in
   `tests/fixtures/archives/README.md` and `EXPECTED_FIXTURES` in
   `tests/test_golden_archives.py`. It has to happen after publishing because the
   script installs the release from PyPI.

## First-time PyPI setup

1. Create the `flat-packager` project on [PyPI](https://pypi.org/) (or claim the name if
   available).
2. In PyPI → Account settings → Publishing, add a trusted publisher:
   - PyPI project name: `flat-packager`
   - Owner: `tomanizer`
   - Repository: `flat-packager`
   - Workflow: `publish.yml`
   - Environment: `pypi`
3. In GitHub → Repository settings → Environments, create a `pypi` environment (no
   secrets required for trusted publishing). Allow only tags matching `v*`,
   require review by the maintainer and disable administrator bypass.
   Keep self-review available while one person initiates and approves releases.

## Local install after publish

```bash
pip install flat-packager
flat-pack --help
```
