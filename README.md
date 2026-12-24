# Flat Packager

Flat Packager turns a repository into one flat text archive, then rebuilds the
original folder structure from that archive.

The default archive format is newline-delimited JSON. Text files up to 4 MiB
are stored inline as readable UTF-8, and other files as chunked base64. Text
files, binary files, empty directories, and symlinks survive the round trip
byte for byte. Restores check archive paths, duplicate entries, symlink
ancestry, chunk ordering and SHA-256 hashes while writing to a staging
directory. The restored tree moves into place only after validation succeeds.

## Install

Flat Packager requires Python 3.10 or later and has no runtime package
dependencies. Remote clones and Git-based file selection also use Git.

From PyPI:

```bash
python3 -m pip install flat-packager
```

From a checkout:

```bash
python3 -m pip install .
```

For development, use a separate virtual environment per checkout. The
examples use a POSIX shell and Python 3.12, matching the CI tooling jobs.

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python3 -m pip install -e ".[dev]"
make test
make lint
make coverage
make release-check
```

Run `make test` for the unit suite. `make lint` checks code style, formatting
and types with the same pinned Ruff and mypy versions as CI. `make coverage`
reruns the suite with branch coverage and enforces an 85% floor.
`make release-check` runs tests, builds the wheel and source distribution,
and checks both with Twine. It does not publish anything.

The package installs four console commands:

```bash
flat-pack --help
flat-unpack --help
flat-inspect --help
flat-verify --help
```

The repository also keeps compatibility wrappers:

```bash
python3 pack_repo.py --help
python3 unpack_repo.py --help
```

## Upgrading

### Upgrading from 0.6 to 0.7

`flat-pack owner/repo out.txt` used to clone `https://github.com/owner/repo`
whenever no local path `owner/repo` existed, so a mistyped local path was sent
to GitHub. Write `flat-pack gh:owner/repo out.txt` instead. A bare `owner/repo`
that does not exist locally is now an error that suggests the `gh:` form.

Existing v1 and v2 archives, including gzip archives, need no conversion.
Review older exports before sharing them. They may contain credentials in
source URLs, and `flat-inspect` displays the stored values.

### Python API changes coming in 1.0

The Python API keeps the 0.6 defaults and continues to emit
`DeprecationWarning` for the following changes planned for 1.0.

| Change in 1.0 | Do this now to be unaffected |
|---|---|
| `build_archive()` defaults to `text_encoding="auto"` (was `"base64"`) | Pass `text_encoding` explicitly |
| `build_archive()` defaults to `respect_gitignore=True` (was `False`) | Pass `respect_gitignore` explicitly |
| `build_archive()` options after `source_label` and `restore_archive()` options after `output_dir` are keyword-only | Pass them by name |
| `flat_packager.prepare_source` (clones remote repositories) is removed | No public replacement: clone with `git` yourself and pass the directory to `build_archive`, or use the `flat-pack` CLI |
| `flat_packager.load_and_validate_archive` is removed | Use `inspect_data(archive_path)`, or `restore_archive(..., verify_only=True)` to validate |
| `flat_packager.process_archive` is removed | Use `restore_archive` |

The public API is `build_archive`, `restore_archive`, `inspect_data`,
`ArchiveManifest` and `__version__`. Submodules such as `flat_packager.pack`
are internal. To see the warnings, run your code or tests with
`python -W error::DeprecationWarning`.

### Upgrading from 0.4

0.5.0 changes some `flat-pack` defaults, so the same command can produce a
different archive than before:

| Change | To get the 0.4 behaviour |
|---|---|
| Files ignored by git (`.gitignore`, `.git/info/exclude`) are skipped | `--no-gitignore` |
| Known text files are stored as readable UTF-8, which `flat-unpack` older than 0.4.1 cannot restore | `--text-encoding base64` |
| `--exclude` uses gitignore-style patterns: `name` matches at any depth, `*` no longer crosses `/` (use `**`) | Anchor patterns with a leading `/` or use `**` |
| Nested `.git` directories and submodule `.git` files are skipped | `--include-git` |

The Python API still uses the 0.4 defaults for `build_archive()`
(`text_encoding="base64"` and `respect_gitignore=False`) with the newer
exclude matching. See [CHANGELOG.md](CHANGELOG.md) for the full list.

## Pack a Repository

Pack a local repository:

```bash
flat-pack /path/to/repo repo.flat.txt
```

Pack a GitHub repository with the `gh:` prefix, or any repository by Git URL:

```bash
flat-pack gh:owner/repo repo.flat.txt
flat-pack https://github.com/owner/repo.git repo.flat.txt
```

A bare `owner/repo` is always treated as a local path. If it doesn't exist,
`flat-pack` stops and suggests `gh:owner/repo` rather than guessing, so a
mistyped local path is never sent to GitHub. Clones run with
`GIT_TERMINAL_PROMPT=0`: if git needs a username or password it fails instead
of waiting for input (credential helpers and SSH keys still work).

Archives and Markdown exports omit the username, password, query and
fragment from the source URL. For example,
`https://user@example.org/org/repo.git?ref=main` appears as
`https://example.org/org/repo.git`, including in `flat-inspect`. The scheme,
host, port and repository path normally remain visible. If the URL is
ambiguous, for example when an SSH username contains a literal `#`, the
source label and clone directory name are both `remote`. Local paths and
`gh:owner/repo` labels remain visible.

Git receives the original URL. When it contains credentials, a query or a
fragment, `flat-pack` hides Git's clone output and reports the exit code on
failure. Prefer credential helpers or SSH keys. A URL can still appear in
shell history, process arguments or the clone's `.git/config`, including
with `--keep-clone` or `--include-git`. Source label cleanup leaves file
contents unchanged.

Remote repositories are cloned with `--depth 1` by default. You can select a
branch or tag, include submodules, or request a full clone:

```bash
flat-pack gh:owner/repo repo.flat.txt --branch main
flat-pack gh:owner/repo repo.flat.txt --recurse-submodules
flat-pack gh:owner/repo repo.flat.txt --no-shallow
```

By default, `flat-pack` packs every file and directory under the source except
git metadata: any `.git` directory, and the `.git` pointer files of submodules
and worktrees (`--include-git` keeps them). When the source is a git working
tree, it also skips everything git ignores (`.gitignore`, `.git/info/exclude`
and your global excludes, plus the ignore rules of checked-out submodules), the
same files `git status` hides. Tracked files are always included, even if they match
an ignore rule. This only applies when the source is the top level of a
repository, or a directory with files tracked in it. A plain directory that
happens to sit inside another repository, such as a home-directory dotfiles
repo, is packed in full, with a warning. To pack ignored files as well:

```bash
flat-pack /path/to/repo repo.flat.txt --no-gitignore
```

`flat-pack` warns on stderr when it packs a file that commonly holds
credentials, such as `.env`, `.env.*`, `*.pem`, `*.key`, `id_rsa*`, `.npmrc`,
`.pypirc`, `.netrc` or `credentials*.json`. Templates (`.env.example`) and
public keys (`*.pub`) don't trigger the warning. Use `--fail-on-secrets`, for
example in CI, to make this an error. The check uses filenames only.

Earlier JSONL archives and Markdown exports inside the source tree can be
selected just like other files. An earlier export can carry the contents of
a file you exclude on the next run, even with `--fail-on-secrets`. Archive
fixtures you intentionally keep in the tree follow the usual selection rules.

For repeated exports, use an output directory outside the source tree.
Move earlier exports out of the tree or exclude their paths. For example,
with `repo` as the source directory, run these commands from its parent
directory to write both exports to a sibling directory.

```bash
mkdir -p exports
flat-pack repo exports/repo.flat.txt --exclude .env --fail-on-secrets
flat-pack repo exports/repo.md --output-format markdown --exclude .env --fail-on-secrets
```

Adjust the exclusions for your source tree and review each export before sharing.

`flat-pack` normally stages archives and Markdown exports beside the output
and renames the completed file into place. If it cannot stage beside an
existing writable file, it needs space in the system temporary directory
for the complete output. Validation failures still leave the old file
intact, but an error or interruption during the final copy can leave a
partial file. Devices and FIFOs are written directly.

If the directory walk cannot read a directory, packing stops. Fix its
permissions or leave it out with `--exclude`.

To include only tracked git files:

```bash
flat-pack /path/to/repo repo.flat.txt --tracked-only
```

With `--tracked-only`, files of checked-out submodules are included. Missing
tracked files and uninitialised submodules trigger a warning. If a selected
file's parent directory has become a symlink in the working tree, packing
stops. Restore the directory or exclude its path before trying again.

Packing also stops if a selected file has an unresolved merge conflict that
makes Git list its path more than once. The previous export is left intact.
Resolve the conflict and stage the file with `git add`, or leave it out with
`--exclude`. Conflicts outside the selection do not matter.

Useful options:

```bash
flat-pack /path/to/repo repo.flat.txt --exclude node_modules
flat-pack /path/to/repo repo.flat.txt --max-file-bytes 10485760
flat-pack /path/to/repo repo.flat.txt --include-git
flat-pack /path/to/repo repo.flat.txt --text-encoding base64
```

`--exclude` patterns use gitignore-style matching against repo-relative paths:

- A pattern without `/` matches at any depth: `node_modules` or `*.pyc`.
- A pattern with `/` is anchored to the repo root: `docs/build` or `/dist`.
- `*` and `?` do not cross `/`, and `**` matches any number of directories,
  as in `src/**/*.gen.py` or `**/fixtures`.
- Excluding a directory excludes everything inside it. A trailing `/` is
  allowed and ignored.

To pack only part of a repository, use `--subdir` for one directory and
`--include` for globs, which use the same syntax as `--exclude`. They can be
combined. Archive paths stay relative to the repository root, so a restore
recreates the familiar layout:

```bash
flat-pack /path/to/repo src.flat.txt --subdir src/mypkg
flat-pack gh:owner/repo py.flat.txt --include "**/*.py" --include README.md
flat-pack /path/to/repo docs.flat.txt --subdir docs --include "*.md" --exclude drafts
```

An `--include` pattern that matches a directory includes everything below it.
`--exclude` and `.gitignore` are still applied, and parent directories of
included files are recorded with their modes. Packing fails if `--include`
matches nothing, or if `--subdir` is missing, is not a directory, or is a
symlink.

Paths must be valid UTF-8. Both archive versions also reject names containing
a literal backslash (`\`), even on POSIX. Rename the affected file or directory
or leave it out with `--exclude`.

## Markdown Output for Reading and LLM Context

`--output-format markdown` writes a one-way Markdown document instead of a
restorable archive. It is meant for reading the code, or for pasting it into
an LLM as context:

```bash
flat-pack /path/to/repo repo.md --output-format markdown
flat-pack gh:owner/repo repo.md --output-format markdown --subdir src --include "*.py"
```

The document contains:

- a short header with the source, commit, date and file count;
- a file tree, with symlinks shown as `name -> target`;
- every readable UTF-8 text file up to 4 MiB as a heading followed by a fenced
  code block. The block has a language hint, and its fence is longer than any
  backtick run in the file;
- one line per binary or larger file with its size and SHA-256, but not its
  contents;
- a list of paths skipped by the default excludes.

By default, Markdown output skips noise that rarely helps a reader:

- lockfiles, such as `package-lock.json`, `yarn.lock`, `poetry.lock`,
  `uv.lock`, `Cargo.lock` and `go.sum`;
- dependency and build directories: `node_modules`, `vendor`, `.venv`,
  `dist`, `build` and caches;
- minified files and source maps: `*.min.js`, `*.min.css` and `*.map`.

Use `--no-default-excludes` to include them. These defaults never apply to the
JSONL archive. `.gitignore`, `--exclude`, `--include`, `--subdir`,
`--tracked-only` and the secret-file warnings work the same way in both
formats.

`--format-version`, `--chunk-size` and `--text-encoding` only affect JSONL
archives. Markdown exports cannot be restored. `flat-unpack`, `flat-inspect` and
`flat-verify` reject them with a clear error.

## Text Encoding

By default (`--text-encoding auto`), known text files such as `.py`, `.md`,
`.yaml` and `.json` that are valid UTF-8 are stored as plain UTF-8 JSON
strings, so archives are readable and diffable. Everything else, including
binaries and text files with invalid UTF-8, is stored as base64 chunks. Both
restore byte for byte.

In the archive, text files look like:

```json
{"encoding":"utf8","path":"src/app.py","content":"def main():\n    ..."}
```

Use `--text-encoding utf8` to consider files with any extension for readable
text storage. In the default v2 format, only text files up to 4 MiB are
stored inline. Larger files use base64 chunks to keep memory use bounded.

`--text-encoding base64` encodes every file as base64. Use it when the archive
will be restored with `flat-unpack` older than 0.4.1, which does not understand
UTF-8 records:

```bash
flat-pack /path/to/repo repo.flat.txt --text-encoding base64
```

## Format and Compression

New archives use format version 2 by default. Version 2 stores binary and
large files as metadata plus base64 chunk records. Small text files may be
stored inline as UTF-8. This keeps memory use bounded while packing and
restoring large files. The full format is specified in
[docs/FORMAT.md](docs/FORMAT.md). Each source file is read
once. If a file changes while it is being packed, `flat-pack` stops with a
clear error instead of writing an inconsistent archive.

```bash
flat-pack /path/to/repo repo.flat.txt --chunk-size 1048576
```

To write the legacy inline format:

```bash
flat-pack /path/to/repo repo.v1.flat.txt --format-version 1
```

To gzip-compress an archive:

```bash
flat-pack /path/to/repo repo.flat.txt.gz --compress gzip
```

With `--compress auto` (the default), `flat-pack` writes gzip when the
resolved output path ends in `.gz`. For a symlink, the CLI uses the target
name while Python's `build_archive()` uses the name you pass in. Use
`--compress gzip` or `--compress none` to choose explicitly. Restore,
inspect and verify detect gzip from the file contents.

## Restore a Repository

```bash
flat-unpack repo.flat.txt restored-repo
```

If the output directory already contains files:

```bash
flat-unpack repo.flat.txt restored-repo --overwrite
```

`--overwrite` replaces the directory and deletes its current contents.
It refuses to replace your home directory, the current directory, any
directory containing either of them, or a directory that contains the
archive being restored.

Restores are staged in a temporary sibling directory and moved into place only
after the full archive validates and writes successfully. If validation fails,
the existing output directory is left unchanged.

Validate an archive without writing files:

```bash
flat-unpack repo.flat.txt restored-repo --verify-only
```

You can also validate without naming an output directory:

```bash
flat-verify repo.flat.txt
```

On systems where symlink creation is unavailable:

```bash
flat-unpack repo.flat.txt restored-repo --no-symlinks
```

## Inspect an Archive

```bash
flat-inspect repo.flat.txt
flat-inspect repo.flat.txt --json
flat-inspect repo.flat.txt --limit 20
```

Inspection validates the archive first, then reports version, compression,
source metadata, entry counts, total file bytes, chunk count, largest files, and
symlinks. Paths, symlink targets and header fields come from the archive, so in
text output any control characters in them are shown escaped (for example
`\x1b`) rather than sent to the terminal. `--json` output holds the exact values.

## Safety Model

Flat Packager is intended for moving repository snapshots, not for executing or
trusting their contents. Treat archives from untrusted sources the same way you
would treat a zip file from an untrusted source.

The restore step rejects:

- absolute archive paths
- `..`, `.`, empty, or backslash path segments
- duplicate archive paths
- file or directory records nested underneath an archived symlink or file,
  checked before anything is written for that record
- a symlink or file that would replace a directory other entries live in
- chunk records that are missing, out of order, corrupt, or attached to the
  wrong file
- corrupt base64, size, or SHA-256 data

As a second layer, restores create directories one component at a time without
following symlinks and create files exclusively (`O_EXCL`/`O_NOFOLLOW`). Writes
therefore cannot be routed outside the output directory, including through
names that collide on case-insensitive filesystems such as default macOS.
Every path component is joined only if it stays inside its parent directory.

On Windows, restores also reject names Windows cannot store safely: names
containing `:` (drive-relative paths such as `D:x`, or alternate data
streams), other characters Windows forbids, reserved device names such as
`NUL` or `aux.py`, and names ending in a dot or space.

[docs/FORMAT.md](docs/FORMAT.md#7-validation-performed-on-restore) lists
every validation rule.

Setuid, setgid, and sticky mode bits are stripped on restore. Pass
`--preserve-special-bits` to keep them for archives you trust.

Restored symlinks may still point outside the restored repository, because that
is valid repository content. Use `--no-symlinks` if you want symlink targets
written as text files instead.

## Limitations

- Pack a stable working tree. The checks for changed files and symlinked
  directories cannot detect every concurrent change to the source.
- Binary files, and any file with `--text-encoding base64`, are base64
  encoded, so they take about a third more space than the raw bytes. Use gzip
  compression when archive size matters.
- Legacy format version 1 stores each file as one JSON record and is
  memory-heavy for large files. Version 2 is chunked and is the default.
- Remote GitHub packing depends on local `git` and whatever authentication your
  git installation already has configured.
- Git LFS files are captured as whatever exists in the cloned checkout. If LFS
  smudge is disabled or unavailable, pointer files may be archived instead of
  large objects.
- This stores file bytes, directory modes, file modes, and symlink targets. It
  does not preserve owners, groups, extended attributes, ACLs, hard links,
  timestamps, git history, or ignored remote refs.

## Test

```bash
python3 -m unittest discover -s tests
```

Build a wheel:

```bash
python3 -m pip install ".[dev]"
python3 -m build
```

## Release

See the [project roadmap](docs/ROADMAP.md) for priorities and ways to contribute.

See [CHANGELOG.md](CHANGELOG.md) and [docs/RELEASING.md](docs/RELEASING.md).

```bash
make release-check
```
