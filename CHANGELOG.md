# Changelog

All notable changes to this project are documented in this file.

## [Unreleased]

## [0.7.1] - 2026-12-25

### Fixed

- `--tracked-only` stops before writing if an unresolved merge conflict makes
  a selected path appear more than once. Previously `flat-pack` could replace
  a good snapshot with an archive that failed verification, or repeat the file
  in a Markdown export. Resolve and stage the conflict, or leave the path out
  with `--exclude`.

## [0.7.0] - 2026-12-19

### Upgrading from 0.6.0

- **Use `gh:owner/repo` for GitHub shorthand.** A missing local path such as
  `src/typo` now gives an error and a hint instead of sending the name to
  GitHub. Existing local paths and explicit Git URLs still work.
- The archive format is unchanged. Readers support v1 and v2, including
  gzip. The Python API retains the defaults and migration warnings from 0.6.
  With `build_archive(Path("."), ...)`, subdirectory paths and filters
  stay relative to the repository root.

### Changed

- `flat-unpack --overwrite` refuses to replace your home directory, the
  current directory, ancestors of either, or a directory containing the
  archive. The help now explains that replacement deletes the old contents.
- `flat-pack` disables Git's terminal credential prompt and passes `--`
  before the clone URL. Configure a credential helper or SSH key for
  private repositories.
- Path selection makes fewer filesystem calls on large trees. Packing skips
  an extra scan of base64 data, and restoring decodes inline files once.
  Gzip output uses compression level 6 to favour speed over size.
- The sharing guide explains how to keep previous exports out of a new
  snapshot. `--fail-on-secrets` checks filenames only.

### Fixed

- New archives and Markdown exports omit URL user information, queries and
  fragments from source labels. `flat-pack` suppresses Git's clone output
  when it sanitises the URL. Older exports may still contain credentials.
- Both archive versions reject selected names containing a literal backslash
  before replacing an existing archive. These names previously produced
  archives on POSIX that failed verification.
- `--tracked-only` rejects selected paths below a symlink in the working
  tree. Following the link could include files from outside the source in
  either export format and produce archives that failed verification.
- Walking an unreadable directory now stops both writers with an error that
  names the directory. The walk also checks for queued directories that
  have become symlinks before descending into them.
- `flat-pack` normally stages archives and Markdown exports beside the
  destination and renames the completed file into place. It follows output
  symlinks and preserves existing file modes. If it cannot stage beside an
  existing writable file, it stages in the system temporary directory.
  Validation failures preserve the previous file, but a failed or interrupted
  final copy can leave partial output. Devices and FIFOs are written directly.
- `flat-unpack`, `flat-verify` and `flat-inspect` report damaged gzip streams
  without a traceback. Python callers receive a `ValueError`.
- Ctrl-C reports `interrupted` and exits with status 130. `flat-pack` cleans
  up interrupted clones. If Ctrl-C interrupts the rename of a staged restore
  before it takes effect, `flat-unpack --overwrite` tries to put the previous
  output back.
- If a restore succeeds but cleanup of the previous output fails,
  `flat-unpack` warns where to find the remaining backup.
- `flat-inspect` escapes control characters in archive text displayed on the
  terminal. JSON output retains the original values. CLI warnings and error
  messages escape control characters from archive records.
- Markdown exports with `--tracked-only --subdir` report default exclusions
  only within the requested directory. An unmatched `--include` gives the
  same diagnostic as a JSONL archive.

### Packaging and tests

- The source distribution includes the format example, test helper and
  released archives needed to run its test suite.
- Compatibility tests now restore a 0.5.2 text file one byte above the
  4 MiB inline limit. Additional tests cover corrupt archives, interrupted
  writes, overwrite safeguards, source labels and repeated exports.
- Local and CI lint checks share pinned tools. CI tests the installed wheel
  and requires at least 85% coverage including branches.

## [0.6.0] - 2026-12-01

### Deprecated

- `flat_packager.prepare_source`, `flat_packager.process_archive` and
  `flat_packager.load_and_validate_archive` are internal. They are no longer
  in `__all__`, still importable from `flat_packager` with a
  `DeprecationWarning`, and will be removed in 1.0. The public API is
  `build_archive`, `restore_archive`, `inspect_data`, `ArchiveManifest` and
  `__version__`; submodules are internal.
- Calling `build_archive()` without `text_encoding` or `respect_gitignore`
  emits a `DeprecationWarning`. In 1.0 their defaults change to the CLI's,
  `"auto"` and `True`. Pass both explicitly to keep the current behaviour
  (`text_encoding="base64"`, `respect_gitignore=False`) or opt in early.
- Passing `build_archive()` options after `source_label`, or
  `restore_archive()` options after `output_dir`, positionally emits a
  `DeprecationWarning`. They become keyword-only in 1.0.

### Changed

- `inspect_data(archive_path)` now loads and validates the archive itself; the
  `manifest` argument is optional.
- `build_archive()` options `tracked_only`, `include_git`, `exclude_patterns`
  and `max_file_bytes`, and `restore_archive()` options `overwrite`,
  `verify_only` and `no_symlinks`, now have defaults (`False`, `False`, no
  excludes, no limit; `False`, `False`, `False`).

## [0.5.2] - 2026-12-01

### Security

- **Fixed a path traversal in `flat-unpack` on Windows.** Archive paths
  containing a drive-relative component such as `D:file` (or `sub/D:file`)
  were joined as a path on another drive, so a crafted archive could write
  files outside the output directory, into the current directory of that
  drive. Reproduced on a Windows CI runner with
  0.5.1; earlier versions use the same path validation and are believed
  affected. Linux and macOS are not affected.
- On Windows, restores now reject path components containing `:` or other
  characters Windows forbids, reserved device names (`NUL`, `aux.py`, `COM1`,
  ...), and names ending in a dot or space. Previously `file:stream` was
  written as a hidden NTFS alternate data stream and `name.` was silently
  restored as `name`.
- On all platforms, each path component is now only joined if the result
  stays inside its parent directory, as a second layer of defence.

### Added

- Windows CI job (`windows-latest`, Python 3.12) and Windows restore safety
  tests.

## [0.5.1] - 2026-12-01

### Fixed

- Text dotfiles such as `.gitignore`, `.gitattributes`, `.gitmodules`,
  `.editorconfig`, `.dockerignore` and `.env` (plus `.env.*` variants like
  `.env.example`) are now recognised as text and stored as readable UTF-8
  with `--text-encoding auto`, and shown in full in `--output-format markdown`
  exports. Previously they were always stored as base64, because dotfiles
  have no file extension as far as the detection was concerned (#26).
  Archives restore the same either way.

## [0.5.0] - 2026-12-01

### Changed

- **`flat-pack` now defaults to `--text-encoding auto`**, so known text files
  are stored as readable UTF-8 instead of base64. Archives still restore byte
  for byte. These archives need `flat-unpack` 0.4.1 or newer. Pass
  `--text-encoding base64` for archives that older versions can restore. The
  `build_archive()` API keeps `text_encoding="base64"` as its default.
- **`flat-pack` now respects `.gitignore` by default** when the source is a git
  working tree, skipping the files `git status` hides (tracked files are always
  included), including files ignored inside checked-out submodules. Use
  `--no-gitignore` for the previous pack-everything behaviour.
  The `build_archive()` API keeps the old default (`respect_gitignore=False`).
- With `--text-encoding auto|utf8`, only text files up to 4 MiB are stored
  inline as UTF-8. Larger files are stored as base64 chunks (format v2).
- `--exclude` now uses gitignore-style matching. A pattern without `/`
  (`node_modules`, `*.pyc`) matches at any depth. A pattern with `/` is
  anchored to the repo root. `*` no longer matches across `/` (use `**`).
  Excluding a directory excludes everything below it. Invalid patterns such
  as `[z-a]` are reported as errors.
- Git metadata is now skipped at every depth, not just at the top level: `.git`
  directories of nested repositories and the `.git` pointer files of
  submodules and worktrees are left out unless `--include-git` is given.
  `--subdir .git` (or a path inside it) also requires `--include-git`. Like
  git, `.git` is matched case-insensitively.

### Added

- `--output-format markdown`: a one-way, readable export for reading code or
  for LLM context. It contains a file tree and fenced file bodies, and lists
  binary and large files as size and SHA-256 only. By default it skips
  lockfiles, dependency and build directories, and minified files (turn this
  off with `--no-default-excludes`). The restore tools reject these exports.
- `--include GLOB` (repeatable) to pack only matching paths. It uses the same
  gitignore-style syntax as `--exclude`, which is applied afterwards.
- `--subdir PATH` to pack a single directory. Archive paths stay relative to
  the repository root, and the header records `subdir`.
- Warnings for likely secret files (`.env`, `*.pem`, `*.key`, `id_rsa*`,
  `.npmrc`, `credentials*.json`, ...) and `--fail-on-secrets` to turn them
  into an error.

### Fixed

- `flat-unpack --preserve-special-bits` now actually keeps setuid and setgid
  bits. The mode was applied before the file contents were flushed, and Linux
  and macOS clear these bits when an unprivileged process writes to a file.
- After a failed pack, cleanup attempts to remove a partial regular file
  and skips devices such as `/dev/null`. Option errors
  (such as a `--subdir` that is ignored or inside `.git`, or `--include`
  matching nothing) are reported before the output is opened, so an existing
  file of that name is left untouched.
- Packing now uses bounded memory for format version 2. Files are opened and
  read once, with the hash computed while chunks are written. Previously every
  file was read fully into memory and read two or three times.
- A file that changes while it is being packed now fails with a clear
  "changed while packing" error instead of producing an archive whose header
  hash, size and chunks disagree.
- Packing opens files with `O_NOFOLLOW`, so a file swapped for a symlink
  mid-pack is rejected rather than followed.
- `--tracked-only` no longer crashes on tracked files deleted from the working
  tree; they are skipped with a warning.
- `--tracked-only` now includes the files of checked-out submodules instead of
  packing them as empty directories, and warns about submodules that are not
  checked out.
- Remote sources now record the repository name as `root_name` (e.g. `widgets`
  for `owner/widgets` or `.../widgets.git`) instead of always `repo`.
- File names that are not valid UTF-8 are rejected at pack time with a clear
  error instead of producing an archive that fails to restore.
- A symlink inside the repo that points at the output archive is now packed
  as a symlink instead of being silently dropped.

## [0.4.2] - 2026-11-29

### Security

- **Fixed a path traversal in `flat-unpack` affecting 0.4.0 and 0.4.1.** A
  crafted archive containing a symlink followed by entries nested under it
  (for example `link -> /some/dir` and `link/file`) could write files and
  create directories outside the output directory. The restore reported an
  error and removed its staging directory, but the escaped writes remained.
  The single-pass restore introduced in 0.4.0 checked symlink ancestry only
  after all entries had been written. On case-insensitive filesystems (default
  macOS) the same escape was possible via case variants (`Link` / `link`).
  Upgrade before restoring archives from untrusted sources.
- Nested-path checks now run per record, before anything is written for it.
- Restores now create directories component by component without following
  symlinks and create files with `O_EXCL | O_NOFOLLOW`, so no write can leave
  the output directory even if a validation check is bypassed.
- Setuid, setgid, and sticky bits are stripped on restore by default. Use the
  new `--preserve-special-bits` flag to keep them.

### Fixed

- A `utf8` file record with invalid (surrogate) content raised an uncaught
  `TypeError`; it is now reported as a normal validation error.
- The symlink-ancestor test wrote `/tmp/owned.txt` on every run; tests now use
  their own temporary directory and assert nothing escapes it.

## [0.4.1] - 2026-06-11

### Added

- `--text-encoding auto|utf8|base64` for `flat-pack`
- Known text files (`.py`, `.md`, `.yaml`, `.json`, etc.) can be stored as
  readable UTF-8 JSON strings instead of base64
- Binary files continue to use base64 chunks in v2 archives

## [0.4.0] - 2026-06-11

### Added

- Single-pass restore: validate and write archives in one read instead of two
- `Makefile` with `test`, `build`, `dist-check`, and `release-check` targets
- PyPI publish workflow (`.github/workflows/publish.yml`) with trusted publishing
- Release documentation in `docs/RELEASING.md`
- Public programmatic API exported from `flat_packager`
- Tests for non-empty output handling, chunk path mismatches, and `--no-symlinks`

### Fixed

- `flat-unpack` now reports a clean CLI error when the output directory is not empty
  (previously raised an uncaught `FileExistsError`)
- Chunk path mismatch error messages now name both the chunk path and the open file

## [0.3.0] - prior release

- Chunked archive format (v2) with `flat-inspect` and `flat-verify` commands
- Gzip compression support
- Remote git clone packing (`owner/repo` shorthand)
- Staged restore with full validation before write
