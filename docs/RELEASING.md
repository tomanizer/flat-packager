# Releasing flat-packager

## PyPI package name

Publish this project as `flat-packager`.

Console scripts: `flat-pack`, `flat-unpack`, `flat-inspect`, `flat-verify`.

## Release checklist

1. Verify the release version in `pyproject.toml` and `src/flat_packager/__init__.py`.
2. Move changelog entries from `## Unreleased` to a dated release heading in
   `CHANGELOG.md`.
3. Run:

   ```bash
   make release-check
   ```

4. Merge the release PR.
5. Create a GitHub release tag, for example `v0.4.0`.
6. Confirm PyPI trusted publishing is configured for:

   - Owner/repository: `tomanizer/flat-packager`
   - Workflow: `.github/workflows/publish.yml`
   - Environment: `pypi`
   - PyPI project: `flat-packager`

7. Publish the GitHub release. The `Publish` workflow builds, checks, and uploads the
   wheel/sdist to PyPI after environment approval. Verify the tag and commit
   before approving the deployment. Manual dispatch also requires a matching
   release tag. A branch run cannot deploy.
8. If this release writes something the golden archive fixtures don't cover yet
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
