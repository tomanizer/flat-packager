# flat-packager 1.0 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship flat-packager 1.0.0 with a stable archive format, CLI and Python API, by way of a 0.6.0 release that deprecates everything 1.0 changes.

**Architecture:** Two releases. 0.6.0 adds golden-archive compatibility tests, makes three internal functions private behind package-level deprecation shims, and emits `DeprecationWarning` wherever a caller relies on an API default or positional argument that 1.0 changes. 1.0.0 then flips the `build_archive()` defaults to match the CLI, makes options keyword-only, removes the shims, and documents the compatibility promise.

**Tech Stack:** Python ≥ 3.10, stdlib only at runtime, `unittest`, ruff, mypy, GitHub Actions, PyPI trusted publishing.

**Spec:** GitHub issues #36 (tracking), #33 (golden archives), #34 (public API), #35 (compatibility promise), plus these owner decisions made on 2026-12-01:
- `build_archive()` defaults are aligned with the CLI **via a 0.6 deprecation release**, then flipped in 1.0.
- `prepare_source`, `process_archive` and `load_and_validate_archive` become **private** (deprecation shim in 0.6, removed in 1.0).

## Global Constraints

- Supported Python: `>=3.10` (CI: 3.10–3.14 on Ubuntu; 3.10/3.14 macOS; 3.10/3.12/3.14 Windows). Every task's tests must pass on all of them.
- No new runtime dependencies.
- Lines ≤ 100 chars (`ruff.toml`); `make lint` (ruff check, ruff format --check, mypy) must pass.
- Public API after 1.0 is exactly: `ArchiveManifest`, `__version__`, `build_archive`, `inspect_data`, `restore_archive`. Submodules (`flat_packager.pack`, `.unpack`, …) are internal.
- Deprecations use `warnings.warn(..., DeprecationWarning, stacklevel=2)` so the warning points at the caller's line.
- The `flat-pack` CLI must never emit a `DeprecationWarning` (it passes every option explicitly).
- Restore behaviour and the archive format do not change in either release.
- Each task is one branch + PR into `main`, merged only when CI is green. Commit messages end with the `Co-Authored-By` line from the session.
- Releasing (tag + GitHub release, which publishes to PyPI) is confirmed with the owner before it happens.

## Review Focus

1. **Fixture archives on Windows checkouts.** `actions/checkout` on Windows runs with `core.autocrlf=true`; fixture archives (and their `.gz` siblings) must be byte-identical on every OS → `.gitattributes` marks `tests/fixtures/archives/** -text binary`; Task 1 tests the SHA-256 of each fixture file against the recorded value.
2. **`inspect_data` without a manifest.** Once the loader is private, a public caller has no way to build an `ArchiveManifest` → `inspect_data(archive_path)` must load the archive itself (Task 2 test `test_inspect_data_loads_archive_when_no_manifest`).
3. **Explicit arguments must stay silent.** A caller passing `text_encoding=` and `respect_gitignore=` explicitly, or a CLI run, must get no warning → Task 3 tests `test_explicit_options_do_not_warn` and `test_cli_pack_emits_no_deprecation_warning`.
4. **Symlinks and exec bits in golden fixtures on Windows.** Windows runners can't reliably create symlinks or keep exec bits → Task 1 restores with `no_symlinks=True` on Windows (symlink becomes a file holding `target + "\n"`) and only compares the exec bit on POSIX.
5. **Respecting `.gitignore` by default in the 1.0 API.** A caller packing a plain directory (not a git tree) must get every file, as before → Task 5 test `test_default_packs_plain_directory_in_full`.

---

## Phase 1: 0.6.0

### Task 1: Golden archive compatibility tests (#33)

**Files:**
- Create: `tests/golden_tree.py`: builds the canonical source tree and describes the expected restore
- Create: `scripts/make_golden_archives.sh`: generates the fixtures for one released version
- Create: `tests/fixtures/archives/<version>/<variant>` (generated, committed)
- Create: `tests/fixtures/archives/SHA256SUMS`, `tests/fixtures/archives/README.md`
- Create: `.gitattributes`
- Create: `tests/test_golden_archives.py`
- Modify: `docs/RELEASING.md` (release checklist step)

**Interfaces:**
- Produces: `golden_tree.build_tree(dest: Path) -> None` and `golden_tree.describe(root: Path) -> dict[str, tuple]`. `describe` maps each repo-relative POSIX path to `("dir",)`, `("file", sha256_hex, is_executable)` or `("symlink", target)`. It is used by Task 5 as well.

Canonical tree, all deterministic:
- `README.md`: ASCII text; `src/app.py`: UTF-8 text with non-ASCII (`"größe = 1\n"`), mode 0o755
- `data/blob.bin`: 3000 bytes `bytes(range(256)) * 11 + bytes(184)` (forces several chunks at `--chunk-size 1024`)
- `empty.txt`: 0 bytes; `.gitignore`: `"*.log\n"` (a dotfile, packed because the tree is not a git repo)
- `docs/naïve-ünïcode.md`: non-ASCII filename
- `empty_dir/`: empty directory
- `link-to-readme`: symlink → `README.md`

Variants per version (file names under `tests/fixtures/archives/<version>/`):

| Version | Variant file | `flat-pack` flags |
|---|---|---|
| 0.4.2 | `v1-base64.flat.txt` | `--format-version 1` |
| 0.4.2 | `v2-base64.flat.txt` | `--chunk-size 1024` |
| 0.4.2 | `v2-base64.flat.txt.gz` | `--chunk-size 1024 --compress gzip` |
| 0.5.2 | `v1-utf8.flat.txt` | `--format-version 1` |
| 0.5.2 | `v2-auto.flat.txt` | `--chunk-size 1024` |
| 0.5.2 | `v2-auto.flat.txt.gz` | `--chunk-size 1024` (`.gz` suffix → auto gzip) |

The ">4 MiB text goes chunked" case is a writer decision. On the reader side it is the same chunk records, already covered by `--chunk-size 1024`, so there is no large fixture.

- [ ] **Step 1: Write `.gitattributes`** with `tests/fixtures/archives/** -text binary`.

- [ ] **Step 2: Write `tests/golden_tree.py`** with `build_tree` and `describe` as specified above (`describe` uses `os.lstat`, sorts nothing, and returns a plain dict).

- [ ] **Step 3: Write `scripts/make_golden_archives.sh VERSION`.** It creates a throwaway venv in a temp dir, runs `pip install flat-packager==VERSION`, builds the tree in a temp dir **outside any git repo** with `python3 -c 'import sys; sys.path.insert(0, "tests"); import golden_tree; golden_tree.build_tree(...)'`, runs `flat-pack` once per variant row for that version into `tests/fixtures/archives/VERSION/`, then regenerates `SHA256SUMS` (`shasum -a 256` over all fixtures, sorted, relative paths).

- [ ] **Step 4: Generate the fixtures** by running `scripts/make_golden_archives.sh 0.4.2` and then `scripts/make_golden_archives.sh 0.5.2`.
Expected: 6 files plus `SHA256SUMS`, each fixture < 20 KiB.

- [ ] **Step 5: Write `tests/fixtures/archives/README.md`**: what the fixtures are, that they must never be regenerated or edited (only added), and how to add one with the script.

- [ ] **Step 6: Write the failing test `tests/test_golden_archives.py`**

```python
class GoldenArchiveTests(unittest.TestCase):
    def test_fixture_bytes_match_sha256sums(self): ...
        # every line of SHA256SUMS matches the file on disk; every fixture is listed
    def test_every_fixture_restores_to_canonical_tree(self): ...
        # for each fixture (subTest per path): restore_archive(fixture, tmp/out,
        #   overwrite=False, verify_only=False, no_symlinks=(os.name == "nt"))
        # expected = describe(tree built by build_tree); actual = describe(tmp/out)
        # on Windows: expected["link-to-readme"] == ("file", sha256(b"README.md\n"), False)
        # on Windows: drop is_executable from file tuples before comparing
        # assertEqual(actual, expected)
    def test_every_fixture_verifies(self): ...
        # restore_archive(..., verify_only=True) returns without error for each fixture
    def test_fixture_matrix_is_complete(self): ...
        # assertEqual(set of "<version>/<variant>" on disk, the 6 names in the table above)
```

- [ ] **Step 7: Run it.**
Run: `python3 -m unittest tests.test_golden_archives -v`
Expected: PASS. If a restore fails, the reader has broken compatibility: stop and report, and don't edit the fixture.

- [ ] **Step 8: Add to `docs/RELEASING.md`** a step before "Merge the release PR": "After publishing, run `scripts/make_golden_archives.sh <new version>` only if this release writes something earlier fixtures don't cover (new encoding, record type or format version); add its rows to the README table and to `test_fixture_matrix_is_complete`."

- [ ] **Step 9: `make lint && make test`, commit, PR "Add golden archive compatibility tests (#33)".** Merge when CI is green on all OSes.

### Task 2: Make internal functions private, make `inspect_data` self-sufficient (#34)

**Files:**
- Modify: `src/flat_packager/pack.py` (rename `prepare_source` → `_prepare_source` and its call site)
- Modify: `src/flat_packager/unpack.py` (rename `process_archive` → `_process_archive`, `load_and_validate_archive` → `_load_and_validate_archive`, and their call sites)
- Modify: `src/flat_packager/inspect.py`, `src/flat_packager/verify.py` (imports and call sites)
- Modify: `src/flat_packager/__init__.py`
- Modify: `tests/test_version.py`, `tests/test_roundtrip.py`, `tests/test_pack.py` (use private names)
- Create: `tests/test_public_api.py`

**Interfaces:**
- Produces: `inspect_data(archive_path: Path, manifest: ArchiveManifest | None = None) -> dict[str, Any]`. When `manifest is None` it calls `_load_and_validate_archive(archive_path)`.
- Produces: `flat_packager.__all__ == ["ArchiveManifest", "__version__", "build_archive", "inspect_data", "restore_archive"]`.
- Produces: package-level module `__getattr__(name)` in `__init__.py`. For each of the three old names it warns `DeprecationWarning` with the message `f"flat_packager.{name} is internal and will be removed in 1.0"` and returns the private function. Any other name raises `AttributeError`. Task 5 deletes it.

- [ ] **Step 1: Write failing tests in `tests/test_public_api.py`**

```python
def test_all_is_the_stable_surface(self):
    self.assertEqual(set(flat_packager.__all__),
        {"ArchiveManifest", "__version__", "build_archive", "inspect_data", "restore_archive"})
def test_old_internal_names_warn(self):   # subTest per name
    with self.assertWarnsRegex(DeprecationWarning, rf"flat_packager\.{name} is internal"):
        fn = getattr(flat_packager, name)
    self.assertTrue(callable(fn))
def test_unknown_attribute_raises(self):
    with self.assertRaises(AttributeError): flat_packager.does_not_exist
def test_inspect_data_loads_archive_when_no_manifest(self):
    # build a tiny archive with build_archive(..., text_encoding="auto", respect_gitignore=False)
    data = flat_packager.inspect_data(archive)
    self.assertEqual(data["files"], 1); self.assertEqual(data["version"], 2)
```

Update `tests/test_version.py::test_public_api_exports` to the same five names (or delete it in favour of the new test).

- [ ] **Step 2: Run.** `python3 -m unittest tests.test_public_api -v` should FAIL (`__all__` mismatch, no warning).

- [ ] **Step 3: Do the renames, the `inspect_data` default and the `__getattr__` shim.** Update every import in `src/` and `tests/` (`grep -rn "prepare_source\|process_archive\|load_and_validate_archive" src tests` must show only underscored names, plus the shim's name table).

- [ ] **Step 4: Run** `make lint && make test`. Everything passes and no test triggers the shim's warning (`python3 -W error::DeprecationWarning -m unittest discover -s tests` also passes, except for `test_old_internal_names_warn`, which uses `assertWarns`).

- [ ] **Step 5: Add a CHANGELOG `## Unreleased` → `### Deprecated` entry, commit, open a PR "Make internal API private; inspect_data loads archives itself (#34)", and merge when green.**

### Task 3: Deprecate the `build_archive()`/`restore_archive()` defaults and positional options (#34)

**Files:**
- Create: `src/flat_packager/_deprecation.py`
- Modify: `src/flat_packager/pack.py` (`build_archive`)
- Modify: `src/flat_packager/unpack.py` (`restore_archive`)
- Modify: tests that call `build_archive`/`restore_archive` without the options below (pass them explicitly)
- Create: `tests/test_deprecations.py`

**Interfaces:**
- Produces: `_deprecation.warn_positional(max_positional: int)`, a decorator. If the wrapped function gets more than `max_positional` positional args it warns `DeprecationWarning` with `f"{func.__name__}(): passing options positionally is deprecated; pass them as keyword arguments (required from 1.0)"`. Uses `functools.wraps`, and the warning's `stacklevel` points at the caller. Task 5 deletes the module.
- Produces (0.6 signatures; parameters not listed keep their current defaults):

```python
@warn_positional(3)
def build_archive(root: Path, output_path: Path, source_label: str,
                  tracked_only: bool = False, include_git: bool = False,
                  exclude_patterns: list[str] | None = None,
                  max_file_bytes: int | None = None, ...,
                  text_encoding: str | None = None,       # None → warn, use "base64"
                  ..., respect_gitignore: bool | None = None,  # None → warn, use False
                  ...) -> tuple[int, int]

@warn_positional(2)
def restore_archive(archive_path: Path, output_dir: Path,
                    overwrite: bool = False, verify_only: bool = False,
                    no_symlinks: bool = False,
                    preserve_special_bits: bool = False) -> tuple[int, int]
```

- Exact default-warning messages, one per option, each raised only when that option is `None`:
  - `"build_archive(): text_encoding defaults to 'base64' but will default to 'auto' in 1.0; pass text_encoding explicitly"`
  - `"build_archive(): respect_gitignore defaults to False but will default to True in 1.0; pass respect_gitignore explicitly"`
- `exclude_patterns=None` is treated as `[]`.

- [ ] **Step 1: Write failing tests in `tests/test_deprecations.py`**

```python
def test_text_encoding_default_warns(self)        # assertWarnsRegex(..., "text_encoding defaults to 'base64'"); archive still base64 (inspect records)
def test_respect_gitignore_default_warns(self)    # assertWarnsRegex(..., "respect_gitignore defaults to False")
def test_explicit_options_do_not_warn(self)       # warnings.catch_warnings(); simplefilter("error", DeprecationWarning); call with both explicit → no exception
def test_positional_options_warn(self)            # build_archive(root, out, "x", False, ...) → assertWarnsRegex("passing options positionally")
def test_restore_positional_options_warn(self)    # restore_archive(a, out, False, False, False) → warns
def test_restore_keyword_defaults(self)           # restore_archive(archive_path=a, output_dir=out) restores, no warning
def test_cli_pack_emits_no_deprecation_warning(self)  # subprocess: [sys.executable, "-W", "error::DeprecationWarning", "-m", "flat_packager.pack", src, out]; env={**os.environ, "PYTHONPATH": src_dir}; returncode == 0
```

- [ ] **Step 2: Run.** `python3 -m unittest tests.test_deprecations -v` should FAIL.

- [ ] **Step 3: Implement `_deprecation.py` and the new signatures.** Check the internal callers (`pack.main`, `markdown.py` if it calls `build_archive`, `unpack.main`) and make them pass everything by keyword. Run `grep -n "build_archive(\|restore_archive(" src`.

- [ ] **Step 4: Run** `python3 -W error::DeprecationWarning -m unittest discover -s tests`. Fix every existing test call that now warns by passing the options explicitly. Expected: PASS, with no test relying on the deprecated defaults except in `test_deprecations.py`.

- [ ] **Step 5: `make lint`, add `### Deprecated` CHANGELOG entries, commit, open a PR "Deprecate build_archive/restore_archive defaults and positional options (#34)", and merge when green.**

### Task 4: Release 0.6.0

**Files:** `pyproject.toml`, `src/flat_packager/__init__.py`, `CHANGELOG.md`, `README.md`

- [ ] **Step 1: Bump the version to `0.6.0` in both files.** Move `## Unreleased` to `## [0.6.0] - <date>`.
- [ ] **Step 2: In the README, replace "Upgrading from 0.4" with "Upgrading to 1.0".** Add a table of the API changes coming in 1.0 (the two defaults, keyword-only options, three private names) and what to pass now to stay unaffected. Keep the 0.4 → 0.5 CLI table under a subheading.
- [ ] **Step 3: `make lint && make release-check`** should pass.
- [ ] **Step 4: Open the release PR "Release v0.6.0" and merge when green.** After confirming with the owner, create and publish GitHub release `v0.6.0`. Check that the Publish workflow succeeded and that `pip install flat-packager==0.6.0` works.

---

## Phase 2: 1.0.0

Start no earlier than the 0.6.0 release. A gap of a few weeks gives API users time to see the warnings, and the owner decides how long.

### Task 5: Flip the API defaults, require keyword options, remove the shims (#34)

**Files:**
- Modify: `src/flat_packager/pack.py`, `src/flat_packager/unpack.py`, `src/flat_packager/__init__.py`
- Delete: `src/flat_packager/_deprecation.py`
- Modify: `tests/test_deprecations.py` → rename to `tests/test_api_contract.py`, rewrite as below
- Modify: `tests/test_public_api.py`

**Interfaces (final 1.0 signatures):**

```python
def build_archive(root: Path, output_path: Path, source_label: str, *,
                  tracked_only: bool = False, include_git: bool = False,
                  exclude_patterns: list[str] | None = None,
                  max_file_bytes: int | None = None,
                  format_version: int = ARCHIVE_VERSION,
                  chunk_size: int = DEFAULT_CHUNK_SIZE, compression: str = "auto",
                  text_encoding: str = "auto",
                  max_inline_text_bytes: int = DEFAULT_MAX_INLINE_TEXT_BYTES,
                  respect_gitignore: bool = True, fail_on_secrets: bool = False,
                  include_patterns: list[str] | None = None,
                  subdir: str | None = None) -> tuple[int, int]

def restore_archive(archive_path: Path, output_dir: Path, *,
                    overwrite: bool = False, verify_only: bool = False,
                    no_symlinks: bool = False,
                    preserve_special_bits: bool = False) -> tuple[int, int]
```

- [ ] **Step 1: Write failing tests in `tests/test_api_contract.py`**

```python
def test_default_text_encoding_is_auto(self)          # README.md stored with "encoding": "utf8"
def test_default_respects_gitignore(self)             # git init tmp repo, .gitignore "*.log", a.log untracked → not in archive (skipUnless shutil.which("git"))
def test_default_packs_plain_directory_in_full(self)  # non-git dir with .gitignore "*.log" and a.log → a.log IS in archive
def test_positional_options_rejected(self)            # assertRaises(TypeError): build_archive(root, out, "x", False)
def test_restore_positional_options_rejected(self)    # assertRaises(TypeError): restore_archive(a, out, False)
def test_no_deprecation_warnings(self)                # simplefilter("error", DeprecationWarning); default-only build_archive + restore_archive succeed
```

In `test_public_api.py`, replace `test_old_internal_names_warn` with `test_old_internal_names_removed`, which checks that `assertRaises(AttributeError)` holds for each of the three names.

- [ ] **Step 2: Run.** `python3 -m unittest tests.test_api_contract tests.test_public_api -v` should FAIL.
- [ ] **Step 3: Apply the final signatures, delete `_deprecation.py` and the `__getattr__` shim.** Simplify callers to rely on the new defaults where the CLI passes the same value; the CLI keeps passing everything explicitly.
- [ ] **Step 4: Run** `python3 -W error::DeprecationWarning -m unittest discover -s tests && make lint`. Expected: PASS. `tests.test_golden_archives` must stay untouched and green.
- [ ] **Step 5: Add `### Changed` / `### Removed` CHANGELOG entries, commit, open a PR "1.0 API: CLI-aligned defaults, keyword-only options, remove internals (#34)", and merge when green. Close #34.**

### Task 6: Compatibility promise, exit codes, stable status (#35)

**Files:**
- Create: `tests/test_cli_contract.py`
- Modify: `README.md` (new sections "Python API" and "Compatibility", exit codes), `docs/FORMAT.md` (status line), `pyproject.toml` (classifier)

**Interfaces:**
- Consumes: final API from Task 5; the golden tests from Task 1.

The exit-code contract for all four commands, as they behave today: `0` success; `1` failure (invalid archive, I/O error, refused restore, `--fail-on-secrets` hit, git failure); `2` usage error (argparse).

- [ ] **Step 1: Write `tests/test_cli_contract.py`.** It runs each command via `subprocess` (`[sys.executable, "-m", "flat_packager.<mod>", ...]`, `env={**os.environ, "PYTHONPATH": src}`):

```python
def test_success_exits_0(self)        # pack a tiny dir; unpack, verify, inspect that archive → all 0
def test_failure_exits_1(self)        # verify/inspect/unpack a file containing "not json\n" → 1; pack a missing dir → 1
def test_fail_on_secrets_exits_1(self)  # dir with .env, flat-pack --fail-on-secrets → 1
def test_usage_error_exits_2(self)    # each command with --no-such-flag → 2
```

- [ ] **Step 2: Run** `python3 -m unittest tests.test_cli_contract -v`. Expected: PASS, since this records existing behaviour. If a case fails, report it to the owner before changing either the code or the promise.
- [ ] **Step 3: Write the README sections.**
  - **Python API:** the five public names, their signatures from Task 5, a one-line pack/restore/inspect example, the fact that errors raise `ValueError`/`OSError`, and that submodules are internal.
  - **Compatibility (1.x):**
    - (1) any 1.x reader restores every archive written by any earlier release, enforced by the golden archive tests;
    - (2) CLI flags and exit codes are not removed or changed in meaning, new flags may be added, and changing a default is a breaking change;
    - (3) the five public names follow SemVer;
    - (4) security exception: restore may start rejecting unsafe archives in any release (as 0.5.2 did).
  - **Exit codes:** the table above.
  - Move the "Upgrading to 1.0" section's table into its final 1.0 form.
- [ ] **Step 4: `docs/FORMAT.md`: add "Status: stable for flat-packager 1.x" under the title.** In §8, drop "at least" from "throughout the 1.x releases at least" only if the owner agrees; otherwise leave it.
- [ ] **Step 5: In `pyproject.toml`, change `Development Status :: 3 - Alpha` to `Development Status :: 5 - Production/Stable`.**
- [ ] **Step 6: `make lint && make test`, commit, open a PR "Document the 1.0 compatibility promise (#35)", and merge when green. Close #35 and #33.**

### Task 7: Release 1.0.0 (#36)

- [ ] **Step 1: Bump to `1.0.0` in `pyproject.toml` and `__init__.py`; changelog `## [1.0.0] - <date>`** with a short summary of what is now stable and a pointer to "Upgrading to 1.0".
- [ ] **Step 2: Golden fixtures for 1.0.0:** none needed, because 1.0 writes nothing new (Task 1 Step 8 rule).
- [ ] **Step 3: `make lint && make release-check`** should pass.
- [ ] **Step 4: Open the release PR "Release v1.0.0" and merge when green.** After confirming with the owner, publish GitHub release `v1.0.0`, then check the Publish workflow and `pip install flat-packager==1.0.0`.
- [ ] **Step 5: Close #36 and the `1.0` milestone.**
