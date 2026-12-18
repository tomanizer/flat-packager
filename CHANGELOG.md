# Changelog

All notable changes to this project are documented in this file.

## [Unreleased]

### Changed

- Packing large trees is faster: choosing which paths to pack no longer goes
  through `pathlib` for every path or stats each file several times. On a
  20,000-file tree, path selection dropped from about 2 s to 0.1 s of CPU and
  a whole pack from 9 s to 2.3 s. Archives are byte-identical.
- **`flat-pack` needs `gh:owner/repo` to clone from GitHub.** A bare
  `owner/repo` that does not exist locally used to be cloned from GitHub, so a
  mistyped local path such as `src/typo` was sent there as a repository name.
  It is now an error that suggests `gh:owner/repo`. Git URLs are unchanged.
- `flat-pack` clones with `GIT_TERMINAL_PROMPT=0`, so git fails instead of
  waiting for a username or password; it also passes `--` before the URL.
- `flat-unpack --overwrite` refuses to replace your home directory, the current
  directory, a directory containing either, or a directory containing the
  archive being restored. Its help now says the old contents are deleted, not
  merged.
- gzip archives and exports are written at compression level 6 (as the `gzip`
  command uses) instead of Python's default 9: about twice as fast for source
  code, for archives about 1–2% larger.
- Packing is faster: base64 chunk lines are no longer re-scanned by the JSON
  encoder, and restoring no longer decodes inline files twice.
- `flat-pack` warnings and errors escape control characters like the other
  commands, and a Markdown export whose `--include` matches nothing reports
  the same message as a JSONL archive.
- Document filename-only checks and how to keep earlier exports out of
  repeated exports.

### Fixed

- Archives and Markdown exports now omit URL credentials, queries and
  fragments from source labels. `flat-pack` also suppresses Git's clone
  output for these URLs to keep them out of diagnostics.
- `flat-pack` now rejects selected names containing a literal backslash
  before replacing an existing archive. Both v1 and v2 previously allowed
  these names on POSIX, producing archives that failed verification.
- A directory that cannot be read no longer disappears from the archive, with
  everything in it, while the pack reports success. Packing (JSONL and
  Markdown) now stops with an error naming the directory.
- A failed or interrupted pack no longer destroys an existing archive at the
  output path. Archives and Markdown exports are written to a temporary file
  in a staging directory next to the output and renamed into place when
  complete. An existing output keeps its permissions; a symlinked output is
  written through. If the directory cannot hold a staging file, packing to
  an existing file uses the system temporary directory and a final,
  non-atomic copy. Devices and FIFOs are still written directly.
- A truncated or corrupt gzip archive is reported as a clean error by
  `flat-unpack`, `flat-verify`, `flat-inspect` and the Python API
  (`ValueError`) instead of an `EOFError` or `zlib.error` traceback.
- Ctrl-C in any command prints `interrupted` and exits with status 130 instead
  of a traceback. An interrupted `flat-unpack --overwrite` puts the previous
  output back.
- A successful `flat-unpack --overwrite` whose previous output cannot be fully
  deleted (for example, it held a read-only directory) now succeeds with a
  warning naming where the old copy was left, instead of exiting with an error.
- Ctrl-C during a `flat-pack` clone no longer leaves the partial clone in a
  `repo-flat-clone-*` temporary directory.
- A Markdown export with `--tracked-only --subdir` no longer lists
  default-excluded paths from outside the subdirectory under "Skipped by
  default excludes".
- `flat-inspect` text output and the error messages of `flat-unpack`,
  `flat-verify` and `flat-inspect` escape control characters from the archive
  (paths, symlink targets, header fields), so a hostile archive cannot send
  escape sequences to the terminal.

### Tests

- Restore and verify error paths now have tests: missing end record, data after
  end, each end-count mismatch, chunk index, size and sha256 mismatches, an
  unknown record type, orphan and incomplete chunk streams, and more. Each test
  also checks that nothing was restored and no staging directory was left.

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
- A failed pack no longer leaves a partial archive behind. Only a regular
  file is ever removed (never an output such as `/dev/null`). Option errors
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
