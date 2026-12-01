"""Pack a repository tree into one flat text archive."""

from __future__ import annotations

import argparse
import base64
import contextlib
import errno
import hashlib
import itertools
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata
import warnings
from collections.abc import Iterable, Iterator, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import TextIO
from urllib.parse import urlsplit

from ._deprecation import warn_positional
from ._terminal import run_main
from .archive import (
    ARCHIVE_KIND,
    ARCHIVE_VERSION,
    DEFAULT_CHUNK_SIZE,
    emit_json_line,
    encode_json_line,
    open_archive_for_write,
    resolve_compression,
)
from .patterns import matches_any, validate_patterns
from .secret_files import looks_like_secret
from .text_encoding import TEXT_ENCODING_CHOICES, path_looks_like_text, should_store_as_utf8

# Text files up to this size may be stored inline as UTF-8; larger files are
# always chunked so packing never holds a large file in memory.
DEFAULT_MAX_INLINE_TEXT_BYTES = 4 * 1024 * 1024
# Chunk records for one file are buffered in memory up to this size, then on disk.
_SPOOL_MEMORY_BYTES = 4 * 1024 * 1024
_READ_BLOCK_BYTES = 1024 * 1024
_SOURCE_OPEN_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_BINARY", 0)
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Flatten a GitHub/local repository into one text archive."
    )
    parser.add_argument(
        "source",
        help=(
            "Repository source: a local path, a git URL, or gh:owner/repo for a GitHub repository."
        ),
    )
    parser.add_argument("output", help="Path to write the flat text archive.")
    parser.add_argument(
        "--tracked-only",
        action="store_true",
        help="For local git checkouts, include only files tracked by git.",
    )
    parser.add_argument(
        "--no-gitignore",
        dest="respect_gitignore",
        action="store_false",
        help=(
            "Pack files ignored by .gitignore too. By default, files git ignores "
            "are skipped when the source is a git working tree."
        ),
    )
    parser.add_argument(
        "--fail-on-secrets",
        action="store_true",
        help=(
            "Fail instead of warning when a likely secret file "
            "(.env, *.pem, id_rsa, ...) would be packed."
        ),
    )
    parser.add_argument(
        "--include-git",
        action="store_true",
        help=(
            "Include git metadata (.git directories, and the .git pointer files of "
            "submodules and worktrees) when walking a local directory."
        ),
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help=(
            "Exclude paths matching this gitignore-style glob. A pattern without '/' "
            "matches at any depth (e.g. node_modules, *.pyc); a pattern with '/' is "
            "anchored to the repo root; '**' matches any number of directories. "
            "Can be supplied multiple times."
        ),
    )
    parser.add_argument(
        "--include",
        action="append",
        default=[],
        metavar="GLOB",
        help=(
            "Only pack paths matching this glob (same syntax as --exclude; a "
            "matching directory includes its whole subtree). Can be supplied "
            "multiple times. --exclude is applied afterwards."
        ),
    )
    parser.add_argument(
        "--subdir",
        metavar="PATH",
        help=(
            "Only pack this directory (relative to the repository root). Archive "
            "paths stay relative to the repository root."
        ),
    )
    parser.add_argument(
        "--max-file-bytes",
        type=int,
        default=None,
        help="Fail if any single file is larger than this many bytes.",
    )
    parser.add_argument(
        "--keep-clone",
        action="store_true",
        help="Keep the temporary clone directory when source is a git URL.",
    )
    parser.add_argument(
        "--branch",
        help="Branch or tag to clone when source is a remote git repository.",
    )
    parser.add_argument(
        "--recurse-submodules",
        action="store_true",
        help="Clone submodules when source is a remote git repository.",
    )
    parser.add_argument(
        "--no-shallow",
        action="store_true",
        help="Do a full clone instead of the default depth-1 clone for remote repositories.",
    )
    parser.add_argument(
        "--output-format",
        choices=("jsonl", "markdown"),
        default="jsonl",
        help=(
            "'jsonl' (default) writes a restorable archive. 'markdown' writes a "
            "one-way, human/LLM-readable export (file tree plus fenced file "
            "bodies; binaries summarised) that flat-unpack cannot restore. "
            "--format-version, --chunk-size and --text-encoding do not apply to it."
        ),
    )
    parser.add_argument(
        "--no-default-excludes",
        dest="default_excludes",
        action="store_false",
        help=(
            "Markdown output only: include lockfiles, dependency and build "
            "directories, and minified files, which are skipped by default."
        ),
    )
    parser.add_argument(
        "--format-version",
        choices=("1", "2"),
        default=str(ARCHIVE_VERSION),
        help="Archive format version to write. Version 2 uses chunked file records.",
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=DEFAULT_CHUNK_SIZE,
        help="Chunk size in bytes for format version 2.",
    )
    parser.add_argument(
        "--compress",
        choices=("auto", "none", "gzip"),
        default="auto",
        help="Compress archive output. 'auto' uses gzip for .gz output paths.",
    )
    parser.add_argument(
        "--text-encoding",
        choices=sorted(TEXT_ENCODING_CHOICES),
        default="auto",
        help=(
            "How to store file contents. 'auto' (default) stores known text files "
            "as readable UTF-8 JSON strings and everything else as base64. "
            "'utf8' stores any valid UTF-8 file as readable text. 'base64' encodes "
            "every file, for archives readable by flat-unpack older than 0.4.1."
        ),
    )
    return parser.parse_args()


GITHUB_PREFIX = "gh:"


def github_shorthand(source: str) -> tuple[str, str] | None:
    """``(owner, repo)`` for ``owner/repo``-shaped text, otherwise None."""
    parts = source.split("/")
    if len(parts) == 2 and all(parts) and not any(part in (".", "..") for part in parts):
        return parts[0], parts[1]
    return None


def looks_like_git_source(source: str) -> bool:
    if source.startswith(("http://", "https://", "ssh://", "git@", GITHUB_PREFIX)):
        return True
    return source.endswith(".git")


def normalize_source(source: str) -> str:
    """The URL to clone. Only ``gh:owner/repo`` is expanded to a GitHub URL, so
    a mistyped local path is never sent to GitHub."""
    if source.startswith(GITHUB_PREFIX):
        shorthand = github_shorthand(source[len(GITHUB_PREFIX) :])
        if shorthand is None:
            raise SystemExit(f"expected gh:owner/repo, got: {source}")
        owner, repo = shorthand
        if repo.endswith(".git"):
            repo = repo[: -len(".git")]
        return f"https://github.com/{owner}/{repo}.git"
    return source


def warn(message: str) -> None:
    print(f"warning: {message}", file=sys.stderr)


def repo_name_from_source(source: str) -> str:
    """Derive a directory name for a remote clone from its URL or owner/repo."""
    if "://" in source:
        repo_path = urlsplit(source).path
    elif ":" in source and "@" in source.split(":", 1)[0]:
        repo_path = source.split(":", 1)[1]  # scp-like: git@host:owner/repo.git
    else:
        repo_path = source
    segments = [segment for segment in repo_path.split("/") if segment]
    name = segments[-1] if segments else ""
    if name.endswith(".git"):
        name = name[: -len(".git")]
    if not name or name in {".", ".."} or "\\" in name or "\0" in name:
        return "repo"
    return name


def _prepare_source(
    source: str,
    branch: str | None = None,
    recurse_submodules: bool = False,
    shallow: bool = True,
) -> tuple[Path, str | None]:
    path = Path(source).expanduser()
    if path.exists():
        if branch is not None:
            raise SystemExit("--branch can only be used with remote git repositories")
        return path.resolve(), None

    if not looks_like_git_source(source):
        if github_shorthand(source) is not None:
            raise SystemExit(
                f"source does not exist: {source} "
                f"(to pack the GitHub repository, use {GITHUB_PREFIX}{source})"
            )
        raise SystemExit(f"source does not exist and does not look like a git repo: {source}")

    clone_url = normalize_source(source)
    temp_dir = tempfile.mkdtemp(prefix="repo-flat-clone-")
    clone_path = Path(temp_dir) / repo_name_from_source(source)
    command = ["git", "clone"]
    if shallow:
        command.extend(["--depth", "1"])
    if branch is not None:
        command.extend(["--branch", branch])
    if recurse_submodules:
        command.append("--recurse-submodules")
    command.extend(["--", clone_url, str(clone_path)])
    # Fail instead of stopping at a username/password prompt.
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        subprocess.run(command, check=True, env=env)
    except FileNotFoundError as exc:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise SystemExit("git is required to clone remote repositories") from exc
    except subprocess.CalledProcessError as exc:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise SystemExit(f"git clone failed with exit code {exc.returncode}") from exc
    return clone_path.resolve(), temp_dir


def is_excluded(path: str, patterns: Iterable[str]) -> bool:
    return matches_any(path, patterns)


def is_valid_utf8(rel: str) -> bool:
    try:
        rel.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def safe_relative_path(root: Path, path: Path) -> str:
    rel = path.relative_to(root).as_posix()
    if rel == "." or rel.startswith("../") or rel.startswith("/"):
        raise ValueError(f"unsafe path discovered: {path}")
    try:
        rel.encode("utf-8")
    except UnicodeEncodeError:
        printable = rel.encode("utf-8", errors="surrogateescape").decode("utf-8", errors="replace")
        raise ValueError(
            f"path is not valid UTF-8 and cannot be archived: {printable!r} "
            "(rename it or exclude it with --exclude)"
        ) from None
    return rel


def is_output_file(path: Path, output_path: Path) -> bool:
    """True if ``path`` is the archive being written (not a symlink to it)."""
    if path.is_symlink():
        return False
    try:
        return os.path.samefile(path, output_path)
    except OSError:
        return False


def record_skipped(
    rel: str,
    patterns: Sequence[str],
    skipped: set[str] | None,
    is_dir: bool = False,
) -> bool:
    """If a default-exclude pattern matches ``rel``, note the top-most match."""
    if not patterns or not matches_any(rel, patterns):
        return False
    if skipped is not None:
        parts = rel.split("/")
        for index in range(1, len(parts) + 1):
            prefix = "/".join(parts[:index])
            if matches_any(prefix, patterns):
                is_leaf = index == len(parts)
                if is_valid_utf8(prefix):
                    # A name that is not UTF-8 could never be archived, and
                    # listing it would break the UTF-8 Markdown output.
                    skipped.add(prefix + ("/" if is_dir or not is_leaf else ""))
                break
    return True


def tracked_paths(
    root: Path,
    exclude_patterns: list[str],
    output_path: Path | None = None,
    default_excludes: Sequence[str] = (),
    skipped: set[str] | None = None,
) -> Iterator[Path]:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--recurse-submodules"],
            check=True,
            capture_output=True,
        )
    except FileNotFoundError as exc:
        raise SystemExit("git is required for --tracked-only") from exc
    except subprocess.CalledProcessError as exc:
        message = exc.stderr.decode("utf-8", errors="replace").strip()
        raise SystemExit(f"git ls-files failed: {message}") from exc

    for raw in result.stdout.split(b"\0"):
        if not raw:
            continue
        rel = raw.decode("utf-8", errors="surrogateescape")
        if is_excluded(rel, exclude_patterns):
            continue
        if record_skipped(rel, default_excludes, skipped):
            continue
        path = root / rel
        if not os.path.lexists(path):
            warn(f"skipping tracked file missing from the working tree: {rel}")
            continue
        if path.is_dir() and not path.is_symlink():
            # ls-files lists files only; a directory here is a submodule
            # gitlink whose contents are not checked out.
            warn(
                f"submodule {rel} is not checked out; packing it as an empty "
                "directory (run 'git submodule update --init' to include it)"
            )
        elif output_path is not None and is_output_file(path, output_path):
            continue
        yield path


def gitignored_paths(root: Path) -> set[str] | None:
    """Return the root-relative paths git ignores, or None outside a git work tree.

    Ignored directories are returned as a single entry (``git ls-files
    --directory``), so callers must prune them rather than look up each file.
    """
    try:
        check = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        return None
    if check.returncode != 0 or check.stdout.strip() != b"true":
        return None

    toplevel = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    toplevel_path = toplevel.stdout.decode("utf-8", errors="surrogateescape").strip()
    if toplevel.returncode != 0 or not toplevel_path:
        return None
    if Path(toplevel_path).resolve() != root.resolve():
        # The source is a subdirectory of an enclosing repository. Only apply
        # that repository's ignore rules if the source is actually part of it;
        # otherwise (e.g. a project under a home-directory dotfiles repo that
        # ignores '*') they could silently drop every file.
        tracked = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--", "."],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        if tracked.returncode != 0 or not tracked.stdout:
            warn(
                f"source is inside the git repository at {toplevel_path} but has no "
                "tracked files there; not applying its .gitignore rules"
            )
            return None

    ignored = ignored_here(root)
    if "." in ignored:
        warn("the source directory itself is ignored by git; not applying .gitignore rules")
        return None
    ignored.update(submodule_ignores(root))
    return ignored


def git_ls_files(worktree: Path, *args: str) -> list[str]:
    try:
        result = subprocess.run(
            ["git", "-C", str(worktree), "ls-files", "-z", *args],
            check=True,
            capture_output=True,
        )
    except subprocess.CalledProcessError as exc:
        message = exc.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"git ls-files failed while reading .gitignore rules: {message}") from exc
    return [
        raw.decode("utf-8", errors="surrogateescape") for raw in result.stdout.split(b"\0") if raw
    ]


def ignore_key(rel: str) -> str:
    """Normalise a path for comparison with git's ignored-paths output.

    On macOS git defaults to core.precomposeunicode and prints names in NFC,
    while os.walk returns names as stored on disk, which may be NFD.
    """
    if sys.platform == "darwin":
        return unicodedata.normalize("NFC", rel)
    return rel


def ignored_here(worktree: Path) -> set[str]:
    """Paths (relative to ``worktree``) that git ignores in this repository,
    as :func:`ignore_key` keys."""
    return {
        ignore_key(path.rstrip("/"))
        for path in git_ls_files(
            worktree, "--others", "--ignored", "--exclude-standard", "--directory"
        )
    }


def gitlinks(worktree: Path) -> list[str]:
    """Paths of gitlinks (submodules, embedded repos) at or below ``worktree``.

    ``ls-files --stage`` lists the whole index, so lines are filtered as bytes
    and only the (usually few) gitlinks are decoded.
    """
    try:
        result = subprocess.run(
            ["git", "-C", str(worktree), "ls-files", "-z", "--stage", "--", "."],
            check=True,
            capture_output=True,
        )
    except subprocess.CalledProcessError as exc:
        message = exc.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"git ls-files failed while reading .gitignore rules: {message}") from exc
    return [
        raw.partition(b"\t")[2].decode("utf-8", errors="surrogateescape")
        for raw in result.stdout.split(b"\0")
        if raw.startswith(b"160000 ")
    ]


def submodule_ignores(worktree: Path) -> set[str]:
    """Ignored paths inside the checked-out submodules below ``worktree``.

    The superproject's query does not evaluate a submodule's own ignore rules
    (``ls-files --others`` has no ``--recurse-submodules``), so each one is
    queried separately, recursively. This also covers repositories embedded
    with a plain ``git add`` (gitlinks without a ``.gitmodules`` entry). A
    submodule git cannot read (e.g. a broken ``.git`` pointer) is packed
    without its rules, with a warning.
    """
    found: set[str] = set()
    for rel in gitlinks(worktree):
        submodule = worktree / rel
        if not (submodule / ".git").exists():
            continue  # not checked out; nothing to walk
        try:
            nested = ignored_here(submodule) - {"."}
            nested |= submodule_ignores(submodule)
        except ValueError as exc:
            warn(f"not applying .gitignore rules inside submodule {rel}: {exc}")
            continue
        found.update(ignore_key(f"{rel}/{path}") for path in nested)
    return found


def resolve_subdir(root: Path, subdir: str) -> str:
    """Validate ``--subdir`` and return it as a normalised root-relative path."""
    rel = subdir
    while rel.startswith("./"):
        rel = rel[2:]
    rel = rel.rstrip("/")
    parts = rel.split("/")
    if (
        not rel
        or subdir.startswith("/")
        or "\\" in rel
        or "\0" in rel
        or any(part in ("", ".", "..") for part in parts)
    ):
        raise ValueError(f"unsafe --subdir {subdir!r}: use a relative path inside the source")

    for index in range(len(parts)):
        current = root.joinpath(*parts[: index + 1])
        shown = "/".join(parts[: index + 1])
        try:
            metadata = current.lstat()
        except FileNotFoundError:
            raise ValueError(f"--subdir {rel} does not exist in the source") from None
        if stat.S_ISLNK(metadata.st_mode):
            raise ValueError(f"--subdir {rel}: {shown} is a symlink")
        if not stat.S_ISDIR(metadata.st_mode):
            raise ValueError(f"--subdir {rel}: {shown} is not a directory")
    safe_relative_path(root, root.joinpath(*parts))
    return rel


def is_under(rel: str, directory: str) -> bool:
    return rel == directory or rel.startswith(directory + "/")


def with_parent_dirs(root: Path, entries: Iterable[Path]) -> Iterator[Path]:
    """Yield ``entries`` preceded by any parent directories not yet yielded."""
    emitted: set[Path] = set()
    for path in entries:
        parts = path.relative_to(root).parts
        for index in range(1, len(parts)):
            parent = root.joinpath(*parts[:index])
            if parent not in emitted:
                emitted.add(parent)
                yield parent
        if path.is_dir() and not path.is_symlink():
            if path in emitted:
                continue
            emitted.add(path)
        yield path


def walked_paths(
    root: Path,
    output_path: Path,
    include_git: bool,
    exclude_patterns: list[str],
    ignored: set[str] | None = None,
    start: Path | None = None,
    default_excludes: Sequence[str] = (),
    skipped: set[str] | None = None,
    staging_dirs: Sequence[Path] = (),
) -> Iterator[Path]:
    def unreadable(exc: OSError) -> None:
        # os.walk would otherwise skip the directory, and everything in it, silently.
        where = exc.filename if exc.filename is not None else start or root
        try:
            rel = Path(where).relative_to(root).as_posix()
        except ValueError:
            rel = str(where)
        raise OSError(
            exc.errno,
            f"cannot read directory {rel or '.'}: {exc.strerror} "
            "(fix its permissions or leave it out with --exclude)",
        ) from exc

    for current_root, dir_names, file_names in os.walk(
        start or root, topdown=True, onerror=unreadable
    ):
        current = Path(current_root)
        # Names are validated as UTF-8 only when a path is emitted, so entries
        # that --include leaves out cannot fail the pack.
        rel_current = "" if current == root else current.relative_to(root).as_posix()

        kept_dirs = []
        symlink_dirs = []
        for name in sorted(dir_names):
            path = current / name
            rel = f"{rel_current}/{name}" if rel_current else name
            if not include_git and is_git_metadata_name(name):
                continue
            if is_excluded(rel, exclude_patterns):
                continue
            if ignored and ignore_key(rel) in ignored:
                continue
            if record_skipped(rel, default_excludes, skipped, is_dir=True):
                continue
            if path.is_symlink():
                symlink_dirs.append(path)
                continue
            if is_staging_dir(path, staging_dirs):
                continue
            kept_dirs.append(name)
        dir_names[:] = kept_dirs

        if current != root:
            yield current

        yield from symlink_dirs

        for name in sorted(file_names):
            path = current / name
            rel = f"{rel_current}/{name}" if rel_current else name
            if not include_git and is_git_metadata_name(name):
                # A submodule's or worktree's "gitdir:" pointer file.
                continue
            if is_excluded(rel, exclude_patterns):
                continue
            if ignored and ignore_key(rel) in ignored:
                continue
            if record_skipped(rel, default_excludes, skipped):
                continue
            if is_output_file(path, output_path):
                continue
            yield path


def parent_dirs_for_tracked_files(root: Path, files: Iterable[Path]) -> list[Path]:
    seen: set[Path] = set()
    ordered: list[Path] = []
    for file_path in files:
        for parent in reversed(file_path.relative_to(root).parents):
            if parent == Path("."):
                continue
            full_parent = root / parent
            if full_parent not in seen:
                seen.add(full_parent)
                ordered.append(full_parent)
    return ordered


def symlink_record(root: Path, path: Path) -> dict[str, object]:
    rel = safe_relative_path(root, path)
    metadata = path.lstat()
    mode = stat.S_IMODE(metadata.st_mode)

    return {
        "type": "symlink",
        "path": rel,
        "mode": mode,
        "target": os.readlink(path),
    }


def validate_regular_file(
    metadata: os.stat_result,
    rel: str,
    max_file_bytes: int | None,
) -> None:
    if stat.S_ISLNK(metadata.st_mode):
        raise ValueError(f"expected regular file, got symlink: {rel}")

    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError(f"unsupported filesystem entry: {rel}")

    size = metadata.st_size
    if max_file_bytes is not None and size > max_file_bytes:
        raise ValueError(f"{rel} is {size} bytes, above --max-file-bytes")


def changed_while_packing(rel: str) -> ValueError:
    return ValueError(
        f"{rel} changed while packing; retry when it is not being modified "
        "or exclude it with --exclude"
    )


def open_source_file(path: Path, rel: str) -> int:
    try:
        return os.open(path, _SOURCE_OPEN_FLAGS)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f"expected regular file, got symlink: {rel}") from exc
        raise


def read_up_to(fd: int, limit: int) -> bytes:
    """Read until ``limit`` bytes or EOF, whichever comes first."""
    parts: list[bytes] = []
    remaining = limit
    while remaining > 0:
        data = os.read(fd, min(remaining, _READ_BLOCK_BYTES))
        if not data:
            break
        parts.append(data)
        remaining -= len(data)
    return b"".join(parts)


def ensure_unchanged(fd: int, before: os.stat_result, rel: str) -> None:
    after = os.fstat(fd)
    if after.st_size != before.st_size or after.st_mtime_ns != before.st_mtime_ns:
        raise changed_while_packing(rel)


def is_text_candidate(rel: str, text_encoding: str) -> bool:
    if text_encoding == "base64":
        return False
    return text_encoding == "utf8" or path_looks_like_text(rel)


def emit_file_records(
    handle: TextIO,
    root: Path,
    path: Path,
    max_file_bytes: int | None,
    format_version: int,
    chunk_size: int,
    text_encoding: str,
    max_inline_text_bytes: int = DEFAULT_MAX_INLINE_TEXT_BYTES,
    spool_dir: Path | None = None,
) -> tuple[int, int]:
    """Write the records for one regular file and return (chunks, bytes).

    The source file is opened once and read once. Size and hashes are derived
    from the bytes actually read, and a file that changes while it is read
    fails with a clear error instead of producing an inconsistent archive.
    Only inline records (format v1, or UTF-8 text up to
    ``max_inline_text_bytes``) hold a whole file in memory.
    """
    rel = safe_relative_path(root, path)
    fd = open_source_file(path, rel)
    try:
        before = os.fstat(fd)
        validate_regular_file(before, rel, max_file_bytes)
        mode = stat.S_IMODE(before.st_mode)
        expected = before.st_size

        text_candidate = is_text_candidate(rel, text_encoding)
        if format_version == 1 or (text_candidate and expected <= max_inline_text_bytes):
            content = read_up_to(fd, expected + 1)
            if len(content) != expected:
                raise changed_while_packing(rel)
            ensure_unchanged(fd, before, rel)
            digest = hashlib.sha256(content).hexdigest()
            record: dict[str, object] = {
                "type": "file",
                "path": rel,
                "mode": mode,
                "size": expected,
                "sha256": digest,
            }
            if should_store_as_utf8(rel, content, text_encoding):
                record["encoding"] = "utf8"
                record["content"] = content.decode("utf-8")
                emit_json_line(handle, record)
                return 0, expected
            if format_version == 1:
                record["encoding"] = "base64"
                record["content"] = base64.b64encode(content).decode("ascii")
                emit_json_line(handle, record)
                return 0, expected
            blocks: Iterator[bytes] = (
                content[offset : offset + chunk_size]
                for offset in range(0, len(content), chunk_size)
            )
        else:
            blocks = iter(lambda: read_up_to(fd, chunk_size), b"")

        return emit_chunked_file(handle, fd, before, rel, mode, blocks, spool_dir)
    finally:
        os.close(fd)


def emit_chunked_file(
    handle: TextIO,
    fd: int,
    before: os.stat_result,
    rel: str,
    mode: int,
    blocks: Iterator[bytes],
    spool_dir: Path | None = None,
) -> tuple[int, int]:
    """Hash while spooling chunk records, then write the header and chunks.

    The v2 header carries the whole-file hash before its chunks, so chunk
    lines are spooled (in memory up to a limit, then on disk) until the hash
    is known. This keeps the v2 format unchanged and the file read once.
    ``spool_dir`` should be on the same filesystem as the output archive:
    the default temp dir is often a RAM-backed tmpfs, which would defeat the
    point of spilling large files to disk.
    """
    expected = before.st_size
    digest = hashlib.sha256()
    total = 0
    chunk_count = 0
    with tempfile.SpooledTemporaryFile(
        max_size=_SPOOL_MEMORY_BYTES,
        mode="w+b",
        dir=None if spool_dir is None else str(spool_dir),
    ) as spool:
        for block in blocks:
            total += len(block)
            if total > expected:
                raise changed_while_packing(rel)
            digest.update(block)
            line = encode_json_line(
                {
                    "type": "chunk",
                    "path": rel,
                    "index": chunk_count,
                    "size": len(block),
                    "sha256": hashlib.sha256(block).hexdigest(),
                    "content": base64.b64encode(block).decode("ascii"),
                }
            )
            spool.write(line.encode("utf-8"))
            chunk_count += 1
        if total != expected:
            raise changed_while_packing(rel)
        ensure_unchanged(fd, before, rel)

        emit_json_line(
            handle,
            {
                "type": "file",
                "path": rel,
                "mode": mode,
                "size": total,
                "sha256": digest.hexdigest(),
                "encoding": "base64-chunks",
                "chunks": chunk_count,
            },
        )
        spool.seek(0)
        for raw_line in spool:
            handle.write(raw_line.decode("utf-8"))

    return chunk_count, total


def dir_record(root: Path, path: Path) -> dict[str, object]:
    metadata = path.lstat()
    return {
        "type": "dir",
        "path": safe_relative_path(root, path),
        "mode": stat.S_IMODE(metadata.st_mode),
    }


def no_match_message(include_patterns: list[str], subdir: str | None, tracked: bool) -> str:
    scope = "tracked files" if tracked else "paths"
    if include_patterns:
        where = f" under --subdir {subdir}" if subdir is not None else ""
        return f"--include patterns matched nothing: no {scope}{where} match {include_patterns}"
    return f"no {scope} under --subdir {subdir}"


def normalise_selection(
    root: Path,
    exclude_patterns: list[str],
    include_patterns: list[str] | None,
    subdir: str | None,
) -> tuple[list[str], str | None]:
    """Validate the path-selection options shared by every output format."""
    validate_patterns(exclude_patterns)
    includes = list(include_patterns or [])
    validate_patterns(includes)
    if subdir is not None:
        subdir = resolve_subdir(root, subdir)
        if is_excluded(subdir, exclude_patterns):
            raise ValueError(f"--subdir {subdir} is excluded by --exclude")
    return includes, subdir


def is_git_metadata_name(name: str) -> bool:
    # Case-insensitive like git itself: on macOS and Windows '.GIT' *is* '.git'.
    return name.lower() == ".git"


def select_paths(
    root: Path,
    output_path: Path,
    *,
    tracked_only: bool,
    include_git: bool,
    exclude_patterns: list[str],
    respect_gitignore: bool,
    include_patterns: list[str],
    subdir: str | None,
    default_excludes: Sequence[str] = (),
    skipped: set[str] | None = None,
    staging_dirs: Sequence[Path] = (),
) -> Iterator[Path]:
    """Return the directories, files and symlinks to pack, parents first.

    Options must already be validated with :func:`normalise_selection`.
    Paths matching ``default_excludes`` are left out and, if ``skipped`` is
    given, recorded there (directories with a trailing ``/``).

    This is not a generator: option errors, the git queries and (for
    ``tracked_only``) the file list are raised or computed by the call itself,
    so callers can call it before they open, and truncate, the output.
    """
    if (
        subdir is not None
        and not include_git
        and any(is_git_metadata_name(part) for part in subdir.split("/"))
    ):
        raise ValueError(f"--subdir {subdir} is git metadata; pass --include-git to pack it")

    if subdir is not None and default_excludes and matches_any(subdir, default_excludes):
        raise ValueError(
            f"--subdir {subdir} is left out by the default Markdown excludes "
            "(use --no-default-excludes)"
        )

    def selected(rel: str) -> bool:
        if subdir is not None and not is_under(rel, subdir):
            return False
        return not include_patterns or matches_any(rel, include_patterns)

    if tracked_only:
        files = sorted(
            (
                path
                for path in tracked_paths(
                    root, exclude_patterns, output_path.resolve(), default_excludes, skipped
                )
                if selected(path.relative_to(root).as_posix())
            ),
            key=lambda p: p.as_posix(),
        )
        if not files and (include_patterns or subdir is not None):
            raise ValueError(no_match_message(include_patterns, subdir, tracked=True))
        return iter([*parent_dirs_for_tracked_files(root, files), *files])

    ignored = gitignored_paths(root) if respect_gitignore else None
    start = None
    if subdir is not None:
        parts = subdir.split("/")
        if ignored and any(
            ignore_key("/".join(parts[: i + 1])) in ignored for i in range(len(parts))
        ):
            raise ValueError(f"--subdir {subdir} is ignored by .gitignore (use --no-gitignore)")
        start = root.joinpath(*parts)
    walked = walked_paths(
        root,
        output_path.resolve(),
        include_git,
        exclude_patterns,
        ignored,
        start,
        default_excludes,
        skipped,
        staging_dirs,
    )
    if include_patterns:
        walked = (
            path
            for path in walked
            if matches_any(path.relative_to(root).as_posix(), include_patterns)
        )
    return with_parent_dirs(root, walked)


def remove_failed_output(output_path: Path) -> None:
    """Remove a partially written output after a failure.

    Only a regular file is removed: never a device such as /dev/null, a FIFO
    or a symlink. Errors here are swallowed so they cannot mask the original
    failure.
    """
    try:
        if stat.S_ISREG(output_path.lstat().st_mode):
            output_path.unlink()
    except OSError:
        pass


def is_staging_dir(path: Path, staging_dirs: Sequence[Path]) -> bool:
    """True if ``path`` is a staging directory :func:`atomic_output` created
    for this run, so a pack written inside its own source tree does not pick
    up its own half-written output."""
    for staging in staging_dirs:
        if path.name == staging.name:
            try:
                if os.path.samefile(path, staging):
                    return True
            except OSError:
                pass
    return False


@contextlib.contextmanager
def atomic_output(output_path: Path, staging_dirs: list[Path] | None = None) -> Iterator[Path]:
    """Yield the path to write the output to, and put it in place on success.

    A regular file (or a new path) is written in a staging directory next to
    it and renamed over ``output_path`` only once complete, so a failed or
    interrupted pack leaves any previous file untouched. A symlinked output is
    followed, so the link itself is kept. An existing file keeps its mode.

    Anything else, such as ``/dev/null`` or a FIFO, and an output whose
    directory is not writable, is written in place as before. Then, on failure,
    a partly written regular file is removed.

    The staging directory is appended to ``staging_dirs``, if given, so a path
    walk that is still running can leave it out.
    """
    target = Path(os.path.realpath(output_path))
    try:
        existing: os.stat_result | None = target.stat()
    except FileNotFoundError:
        existing = None
    if existing is not None and stat.S_ISREG(existing.st_mode) and not os.access(target, os.W_OK):
        # Renaming would replace a read-only file that opening refuses to touch.
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(target))

    temp_dir: Path | None = None
    if existing is None or stat.S_ISREG(existing.st_mode):
        try:
            temp_dir = Path(
                tempfile.mkdtemp(prefix=f".{target.name}.flat-pack-", dir=target.parent)
            )
        except OSError:
            temp_dir = None  # e.g. a read-only directory holding a writable file

    if temp_dir is None:
        try:
            yield target
        except BaseException:
            remove_failed_output(target)
            raise
        return

    if staging_dirs is not None:
        staging_dirs.append(temp_dir)
    # Same name in a private directory, so gzip records the real file name.
    temp_path = temp_dir / target.name
    try:
        yield temp_path
        if existing is not None:
            os.chmod(temp_path, stat.S_IMODE(existing.st_mode))
        os.replace(temp_path, target)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def spool_dir_for(output_path: Path) -> Path | None:
    """Where to spool chunk records: next to a regular-file output if that
    directory is writable (same filesystem, not a RAM-backed /tmp), otherwise
    the system temp directory (e.g. for /dev/null or a read-only directory).
    """
    try:
        if not stat.S_ISREG(output_path.stat().st_mode):
            return None
    except FileNotFoundError:
        pass
    except OSError:
        return None
    parent = output_path.parent
    return parent if os.access(parent, os.W_OK | os.X_OK) else None


@warn_positional(3)
def build_archive(
    root: Path,
    output_path: Path,
    source_label: str,
    tracked_only: bool = False,
    include_git: bool = False,
    exclude_patterns: list[str] | None = None,
    max_file_bytes: int | None = None,
    format_version: int = ARCHIVE_VERSION,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    compression: str = "auto",
    text_encoding: str | None = None,
    max_inline_text_bytes: int = DEFAULT_MAX_INLINE_TEXT_BYTES,
    respect_gitignore: bool | None = None,
    fail_on_secrets: bool = False,
    include_patterns: list[str] | None = None,
    subdir: str | None = None,
) -> tuple[int, int]:
    """Write an archive of ``root`` to ``output_path``.

    ``respect_gitignore`` skips files git ignores when walking a git working
    tree (the ``flat-pack`` CLI enables it by default). Likely secret files are
    reported on stderr, or rejected with ``fail_on_secrets``.
    ``include_patterns`` keeps only matching paths (``exclude_patterns`` still
    applies), and ``subdir`` restricts packing to one directory while keeping
    root-relative archive paths. The archive is written to a staging file and
    renamed into place when complete, so if packing fails an existing file at
    ``output_path`` is left untouched.

    Leaving ``text_encoding`` (``"base64"``) or ``respect_gitignore`` (``False``)
    unset is deprecated: their defaults change to ``"auto"`` and ``True`` in 1.0.
    """
    if text_encoding is None:
        warnings.warn(
            "build_archive(): text_encoding defaults to 'base64' but will default to 'auto' "
            "in 1.0; pass text_encoding explicitly",
            DeprecationWarning,
            stacklevel=3,
        )
        text_encoding = "base64"
    if respect_gitignore is None:
        warnings.warn(
            "build_archive(): respect_gitignore defaults to False but will default to True "
            "in 1.0; pass respect_gitignore explicitly",
            DeprecationWarning,
            stacklevel=3,
        )
        respect_gitignore = False
    if exclude_patterns is None:
        exclude_patterns = []
    if format_version not in (1, 2):
        raise ValueError(f"unsupported archive format version: {format_version}")
    if chunk_size <= 0:
        raise ValueError("--chunk-size must be greater than zero")
    if max_inline_text_bytes < 0:
        raise ValueError("max_inline_text_bytes must not be negative")
    if text_encoding not in TEXT_ENCODING_CHOICES:
        raise ValueError(f"unsupported text encoding mode: {text_encoding}")
    include_patterns, subdir = normalise_selection(root, exclude_patterns, include_patterns, subdir)

    output_path.parent.mkdir(parents=True, exist_ok=True)

    header = {
        "type": ARCHIVE_KIND,
        "version": format_version,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source": source_label,
        "root_name": root.name,
        "tracked_only": tracked_only,
        "format": "chunked-jsonl" if format_version == 2 else "inline-jsonl",
    }
    if format_version == 2:
        header["chunk_size"] = chunk_size
    if text_encoding != "base64":
        header["text_encoding"] = text_encoding
    if subdir is not None:
        header["subdir"] = subdir

    entry_count = 0
    file_count = 0
    dir_count = 0
    symlink_count = 0
    chunk_count = 0
    byte_count = 0

    # Validate the selection before touching the output, so a rejected
    # command never truncates or removes an existing file. The walk itself is
    # lazy: it skips the staging directory atomic_output adds to this list.
    staging_dirs: list[Path] = []
    paths = select_paths(
        root,
        output_path,
        tracked_only=tracked_only,
        include_git=include_git,
        exclude_patterns=exclude_patterns,
        respect_gitignore=respect_gitignore,
        include_patterns=include_patterns,
        subdir=subdir,
        staging_dirs=staging_dirs,
    )

    # Find the first selected path before opening, so "--include matched
    # nothing" is also reported without truncating an existing file.
    first = next(paths, None)
    if first is None and include_patterns:
        raise ValueError(no_match_message(include_patterns, subdir, tracked=False))
    if first is not None:
        paths = itertools.chain([first], paths)
    spool_dir = spool_dir_for(output_path)

    # Write to a staging file that replaces the output only once complete, so
    # a failed or interrupted pack leaves an existing archive untouched.
    # Chosen from the path asked for, not a symlink's target or the staging file.
    compression = resolve_compression(output_path, compression)
    with atomic_output(output_path, staging_dirs) as write_path:
        with open_archive_for_write(write_path, compression=compression) as handle:
            emit_json_line(handle, header)

            for path in paths:
                if path.is_dir() and not path.is_symlink():
                    record = dir_record(root, path)
                    dir_count += 1
                    emit_json_line(handle, record)
                elif path.is_symlink():
                    record = symlink_record(root, path)
                    symlink_count += 1
                    emit_json_line(handle, record)
                else:
                    rel = safe_relative_path(root, path)
                    if looks_like_secret(rel):
                        if fail_on_secrets:
                            raise ValueError(
                                f"refusing to pack likely secret file: {rel} "
                                "(exclude it with --exclude, or drop --fail-on-secrets)"
                            )
                        warn(f"packing likely secret file: {rel}")
                    chunks, size = emit_file_records(
                        handle,
                        root,
                        path,
                        max_file_bytes,
                        format_version,
                        chunk_size,
                        text_encoding,
                        max_inline_text_bytes,
                        spool_dir=spool_dir,
                    )
                    chunk_count += chunks
                    byte_count += size
                    file_count += 1
                entry_count += 1

            emit_json_line(
                handle,
                {
                    "type": "end",
                    "entries": entry_count,
                    "files": file_count,
                    "dirs": dir_count,
                    "symlinks": symlink_count,
                    "chunks": chunk_count,
                    "bytes": byte_count,
                },
            )

    return entry_count, file_count


def _main() -> int:
    args = parse_args()
    temp_dir: str | None = None
    try:
        root, temp_dir = _prepare_source(
            args.source,
            branch=args.branch,
            recurse_submodules=args.recurse_submodules,
            shallow=not args.no_shallow,
        )
        if not root.is_dir():
            raise SystemExit(f"source is not a directory: {root}")

        output_path = Path(args.output).expanduser().resolve()
        if args.output_format == "markdown":
            from .markdown import build_markdown

            entries, files = build_markdown(
                root=root,
                output_path=output_path,
                source_label=args.source,
                tracked_only=args.tracked_only,
                include_git=args.include_git,
                exclude_patterns=args.exclude,
                max_file_bytes=args.max_file_bytes,
                compression=args.compress,
                respect_gitignore=args.respect_gitignore,
                fail_on_secrets=args.fail_on_secrets,
                include_patterns=args.include,
                subdir=args.subdir,
                default_excludes=args.default_excludes,
            )
            print(f"wrote {output_path} (markdown, {entries} entries, {files} files)")
            return 0
        entries, files = build_archive(
            root=root,
            output_path=output_path,
            source_label=args.source,
            tracked_only=args.tracked_only,
            include_git=args.include_git,
            exclude_patterns=args.exclude,
            max_file_bytes=args.max_file_bytes,
            format_version=int(args.format_version),
            chunk_size=args.chunk_size,
            compression=args.compress,
            text_encoding=args.text_encoding,
            respect_gitignore=args.respect_gitignore,
            fail_on_secrets=args.fail_on_secrets,
            include_patterns=args.include,
            subdir=args.subdir,
        )
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if temp_dir is not None:
            if args.keep_clone:
                print(f"kept clone at {temp_dir}", file=sys.stderr)
            else:
                shutil.rmtree(temp_dir, ignore_errors=True)

    print(f"wrote {output_path} ({entries} entries, {files} files)")
    return 0


def main() -> int:
    return run_main(_main)


if __name__ == "__main__":
    raise SystemExit(main())
