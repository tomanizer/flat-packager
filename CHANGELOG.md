# Changelog

All notable changes to this project are documented in this file.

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
