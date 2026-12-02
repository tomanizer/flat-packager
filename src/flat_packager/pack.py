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
from operator import attrgetter, itemgetter
from pathlib import Path
from typing import Any, NoReturn, TextIO, TypeVar
from urllib.parse import urlsplit

from ._deprecation import warn_positional
from ._terminal import run_main, warn
from .archive import (
    ARCHIVE_KIND,
    ARCHIVE_VERSION,
    DEFAULT_CHUNK_SIZE,
    emit_json_line,
    encode_json_line_with_content,
    open_archive_for_write,
    resolve_compression,
)
from .patterns import matches_any, validate_patterns
from .secret_files import check_secret
from .text_encoding import TEXT_ENCODING_CHOICES, bytes_look_like_utf8_text, is_text_candidate

T = TypeVar("T")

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


def clone_url(source: str) -> str | None:
    """The URL to clone ``source`` from, or None if it is not a remote source.

    Only ``gh:owner/repo`` is expanded to a GitHub URL, so a mistyped local
    path is never sent to GitHub.
    """
    if source.startswith(GITHUB_PREFIX):
        shorthand = github_shorthand(source.removeprefix(GITHUB_PREFIX))
        if shorthand is None:
            raise SystemExit(f"expected gh:owner/repo, got: {source}")
        owner, repo = shorthand
        return f"https://github.com/{owner}/{repo.removesuffix('.git')}.git"
    if source.startswith(("http://", "https://", "ssh://", "git@")) or source.endswith(".git"):
        return source
    return None


def repo_name_from_source(source: str) -> str:
    """Derive a directory name for a remote clone from its URL or owner/repo."""
    if "://" in source:
        repo_path = urlsplit(source).path
    elif ":" in source and "@" in source.split(":", 1)[0]:
        repo_path = source.split(":", 1)[1]  # scp-like: git@host:owner/repo.git
    else:
        repo_path = source
    segments = [segment for segment in repo_path.split("/") if segment]
    name = (segments[-1] if segments else "").removesuffix(".git")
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

    url = clone_url(source)
    if url is None:
        if github_shorthand(source) is not None:
            raise SystemExit(
                f"source does not exist: {source} "
                f"(to pack the GitHub repository, use {GITHUB_PREFIX}{source})"
            )
        raise SystemExit(f"source does not exist and does not look like a git repo: {source}")

    temp_dir = tempfile.mkdtemp(prefix="repo-flat-clone-")
    clone_path = Path(temp_dir) / repo_name_from_source(url)
    command = ["git", "clone"]
    if shallow:
        command.extend(["--depth", "1"])
    if branch is not None:
        command.extend(["--branch", branch])
    if recurse_submodules:
        command.append("--recurse-submodules")
    command.extend(["--", url, str(clone_path)])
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


# What select_paths yields for each entry: its root-relative POSIX path (not
# yet checked: see checked_rel), its filesystem path, and its kind.
DIR, FILE, SYMLINK = "dir", "file", "symlink"
Selected = tuple[str, str, str]


def safe_relative_path(root: Path, path: Path) -> str:
    return checked_rel(path.relative_to(root).as_posix(), path)


def checked_rel(rel: str, path: str | Path) -> str:
    """Return ``rel`` if it is safe to archive: inside the root and valid UTF-8."""
    if rel in ("", ".") or rel.startswith(("../", "/")):
        raise ValueError(f"unsafe path discovered: {path}")
    if not is_valid_utf8(rel):
        shown = rel.encode("utf-8", errors="surrogateescape").decode("utf-8", errors="replace")
        raise ValueError(
            f"path is not valid UTF-8 and cannot be archived: {shown!r} "
            "(rename it or exclude it with --exclude)"
        )
    return rel


def file_identity(path: str | Path) -> tuple[int, int] | None:
    """``(st_dev, st_ino)`` of ``path`` (following symlinks), or None if it
    cannot be stat'ed. Two paths are the same file (``os.path.samefile``)
    exactly when both identities are known and equal."""
    try:
        metadata = os.stat(path)
    except OSError:
        return None
    return metadata.st_dev, metadata.st_ino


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
    *,
    exclude_patterns: list[str],
    output_path: Path,
    default_excludes: Sequence[str],
    skipped: set[str] | None,
) -> Iterator[Selected]:
    try:
        listing = git_ls_files(root, "--recurse-submodules", failure="git ls-files failed")
    except FileNotFoundError as exc:
        raise SystemExit("git is required for --tracked-only") from exc
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    # The whole list is read before the output is opened, so one stat will do.
    output_id = file_identity(output_path)
    root_str = os.fspath(root)
    for rel in listing:
        if is_excluded(rel, exclude_patterns):
            continue
        if record_skipped(rel, default_excludes, skipped):
            continue
        path = os.path.join(root_str, rel)
        try:
            metadata = os.lstat(path)
        except OSError:
            warn(f"skipping tracked file missing from the working tree: {rel}")
            continue
        if stat.S_ISDIR(metadata.st_mode):
            # ls-files lists files only; a directory here is a submodule
            # gitlink whose contents are not checked out.
            warn(
                f"submodule {rel} is not checked out; packing it as an empty "
                "directory (run 'git submodule update --init' to include it)"
            )
            yield rel, path, DIR
        elif stat.S_ISLNK(metadata.st_mode):
            yield rel, path, SYMLINK
        elif output_id is None or (metadata.st_dev, metadata.st_ino) != output_id:
            yield rel, path, FILE


def gitignored_paths(root: Path) -> set[str] | None:
    """Return the root-relative paths git ignores, or None outside a git work tree.

    Ignored directories are returned as a single entry (``git ls-files
    --directory``), so callers must prune them rather than look up each file.
    """
    if git_rev_parse(root, "--is-inside-work-tree") != "true":
        return None
    toplevel_path = git_rev_parse(root, "--show-toplevel")
    if toplevel_path is None:
        return None
    if Path(toplevel_path).resolve() != root.resolve():
        # The source is a subdirectory of an enclosing repository. Only apply
        # that repository's ignore rules if the source is actually part of it;
        # otherwise (e.g. a project under a home-directory dotfiles repo that
        # ignores '*') they could silently drop every file.
        try:
            tracked = git_ls_files_raw(root, "--", ".")
        except ValueError:
            tracked = b""
        if not tracked:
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


def git_rev_parse(root: Path, *args: str) -> str | None:
    """The output of ``git rev-parse ARGS`` in ``root``, or None if git is
    missing, fails or prints nothing."""
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        return None
    output = result.stdout.decode("utf-8", errors="surrogateescape").strip()
    return output if result.returncode == 0 and output else None


_LS_FILES_FAILURE = "git ls-files failed while reading .gitignore rules"


def git_ls_files_raw(worktree: Path, *args: str, failure: str = _LS_FILES_FAILURE) -> bytes:
    """The NUL-separated output of ``git ls-files -z ARGS``; ValueError on failure."""
    try:
        result = subprocess.run(
            ["git", "-C", str(worktree), "ls-files", "-z", *args],
            check=True,
            capture_output=True,
        )
    except subprocess.CalledProcessError as exc:
        message = exc.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"{failure}: {message}") from exc
    return result.stdout


def git_ls_files(worktree: Path, *args: str, failure: str = _LS_FILES_FAILURE) -> list[str]:
    return [
        raw.decode("utf-8", errors="surrogateescape")
        for raw in git_ls_files_raw(worktree, *args, failure=failure).split(b"\0")
        if raw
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
    return [
        raw.partition(b"\t")[2].decode("utf-8", errors="surrogateescape")
        for raw in git_ls_files_raw(worktree, "--stage", "--", ".").split(b"\0")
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


def missing_parents(root_str: str, rel: str, emitted: set[str]) -> Iterator[Selected]:
    """Yield the ancestors of ``rel`` not in ``emitted``, top-down, adding them.

    ``emitted`` must hold every ancestor of each of its members.
    """
    parts = rel.split("/")
    for index in range(1, len(parts)):
        parent = "/".join(parts[:index])
        if parent not in emitted:
            emitted.add(parent)
            yield parent, os.path.join(root_str, parent), DIR


def with_parent_dirs(root: Path, entries: Iterable[Selected]) -> Iterator[Selected]:
    """Yield ``entries`` preceded by any parent directories not yet yielded."""
    root_str = os.fspath(root)
    emitted: set[str] = set()
    last_parent = ""
    for entry in entries:
        rel, _path, kind = entry
        parent = rel.rpartition("/")[0]
        if parent != last_parent:
            # Walk order keeps siblings together, so this is rarely taken.
            if parent and parent not in emitted:
                yield from missing_parents(root_str, rel, emitted)
            last_parent = parent
        if kind == DIR:
            if rel in emitted:
                continue
            emitted.add(rel)
        yield entry


def walked_paths(
    root: Path,
    *,
    output_path: Path,
    include_git: bool,
    exclude_patterns: list[str],
    ignored: set[str] | None,
    start: Path | None,
    default_excludes: Sequence[str],
    skipped: set[str] | None,
    staging_dirs: Sequence[Path],
) -> Iterator[Selected]:
    root_str = os.fspath(root)
    prefix_len = len(os.path.join(root_str, ""))

    def unreadable(exc: OSError) -> NoReturn:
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

    def left_out(rel: str, name: str, is_dir: bool) -> bool:
        # record_skipped goes last: it records what the default excludes skip.
        return (
            (not include_git and is_git_metadata_name(name))
            or is_excluded(rel, exclude_patterns)
            or bool(ignored and ignore_key(rel) in ignored)
            or record_skipped(rel, default_excludes, skipped, is_dir=is_dir)
        )

    name_of = attrgetter("name")
    # Same order as os.walk(topdown=True) with sorted names: depth first.
    stack = [os.fspath(start or root)]
    while stack:
        current = stack.pop()
        # Names are validated as UTF-8 only when a path is emitted, so entries
        # that --include leaves out cannot fail the pack.
        rel_current = current[prefix_len:].replace(os.sep, "/") if current != root_str else ""
        try:
            with os.scandir(current) as scan:
                listing = list(scan)
        except OSError as exc:
            unreadable(exc)
        # Read after the listing: the output can appear once the walk has started.
        output_id = file_identity(output_path)

        dirs: list[os.DirEntry[str]] = []
        files: list[os.DirEntry[str]] = []
        for entry in listing:
            try:
                is_dir = entry.is_dir()
            except OSError:
                is_dir = False
            (dirs if is_dir else files).append(entry)
        dirs.sort(key=name_of)
        files.sort(key=name_of)

        kept_dirs = []
        symlink_dirs = []
        for entry in dirs:
            name = entry.name
            rel = f"{rel_current}/{name}" if rel_current else name
            if left_out(rel, name, is_dir=True):
                continue
            if entry.is_symlink():
                symlink_dirs.append((rel, entry.path, SYMLINK))
                continue
            if is_staging_dir(entry.path, staging_dirs):
                continue
            kept_dirs.append(entry.path)
        stack.extend(reversed(kept_dirs))

        if current != root_str:
            yield rel_current, current, DIR

        yield from symlink_dirs

        for entry in files:
            name = entry.name
            rel = f"{rel_current}/{name}" if rel_current else name
            # A ".git" file is a submodule's or worktree's "gitdir:" pointer.
            if left_out(rel, name, is_dir=False):
                continue
            if entry.is_symlink():
                yield rel, entry.path, SYMLINK
            elif output_id is None or file_identity(entry.path) != output_id:
                yield rel, entry.path, FILE


def parent_dirs_for_tracked_files(root: Path, files: Iterable[Selected]) -> list[Selected]:
    root_str = os.fspath(root)
    seen: set[str] = {""}
    ordered: list[Selected] = []
    for rel, _path, _kind in files:
        if rel.rpartition("/")[0] not in seen:
            ordered.extend(missing_parents(root_str, rel, seen))
    # A tracked directory may have been replaced by a symlink in the work tree.
    return [(rel, path, SYMLINK if os.path.islink(path) else DIR) for rel, path, _kind in ordered]


def symlink_record(path: str | Path, rel: str) -> dict[str, object]:
    metadata = os.lstat(path)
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


def open_source_file(path: str | Path, rel: str) -> int:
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


def read_exactly(fd: int, before: os.stat_result, rel: str) -> bytes:
    """Read the whole file, failing if it is not ``before.st_size`` bytes long
    or changed while it was read."""
    content = read_up_to(fd, before.st_size + 1)
    if len(content) != before.st_size:
        raise changed_while_packing(rel)
    ensure_unchanged(fd, before, rel)
    return content


def checked_blocks(fd: int, before: os.stat_result, rel: str, block_size: int) -> Iterator[bytes]:
    """Read the file in blocks, failing if it does not come to exactly
    ``before.st_size`` bytes or changed while it was read (checked once the
    last block has been taken)."""
    total = 0
    while block := read_up_to(fd, block_size):
        total += len(block)
        if total > before.st_size:
            raise changed_while_packing(rel)
        yield block
    if total != before.st_size:
        raise changed_while_packing(rel)
    ensure_unchanged(fd, before, rel)


def emit_file_records(
    handle: TextIO,
    path: str | Path,
    rel: str,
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
    fd = open_source_file(path, rel)
    try:
        before = os.fstat(fd)
        validate_regular_file(before, rel, max_file_bytes)
        mode = stat.S_IMODE(before.st_mode)
        expected = before.st_size

        text_candidate = is_text_candidate(rel, text_encoding)
        if format_version == 1 or (text_candidate and expected <= max_inline_text_bytes):
            content = read_exactly(fd, before, rel)
            digest = hashlib.sha256(content).hexdigest()
            record: dict[str, object] = {
                "type": "file",
                "path": rel,
                "mode": mode,
                "size": expected,
                "sha256": digest,
            }
            if text_candidate and bytes_look_like_utf8_text(content):
                record["encoding"] = "utf8"
                record["content"] = content.decode("utf-8")
                emit_json_line(handle, record)
                return 0, expected
            if format_version == 1:
                record["encoding"] = "base64"
                content_b64 = base64.b64encode(content).decode("ascii")
                handle.write(encode_json_line_with_content(record, content_b64))
                return 0, expected
            blocks: Iterator[bytes] = (
                content[offset : offset + chunk_size]
                for offset in range(0, len(content), chunk_size)
            )
        else:
            blocks = checked_blocks(fd, before, rel, chunk_size)

        return emit_chunked_file(handle, rel, mode, blocks, spool_dir)
    finally:
        os.close(fd)


def emit_chunked_file(
    handle: TextIO,
    rel: str,
    mode: int,
    blocks: Iterator[bytes],
    spool_dir: Path | None = None,
) -> tuple[int, int]:
    """Hash while spooling chunk records, then write the header and chunks.

    The v2 header carries the whole-file hash before its chunks, so chunk
    lines are spooled (in memory up to a limit, then on disk) until the hash
    is known. This keeps the v2 format unchanged and the file read once.
    ``blocks`` must already guard against the file changing while it is read
    (see :func:`checked_blocks`).
    ``spool_dir`` should be on the same filesystem as the output archive:
    the default temp dir is often a RAM-backed tmpfs, which would defeat the
    point of spilling large files to disk.
    """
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
            digest.update(block)
            line = encode_json_line_with_content(
                {
                    "type": "chunk",
                    "path": rel,
                    "index": chunk_count,
                    "size": len(block),
                    "sha256": hashlib.sha256(block).hexdigest(),
                },
                base64.b64encode(block).decode("ascii"),
            )
            spool.write(line.encode("utf-8"))
            chunk_count += 1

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


def dir_record(path: str | Path, rel: str) -> dict[str, object]:
    metadata = os.lstat(path)
    return {
        "type": "dir",
        "path": rel,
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
) -> Iterator[Selected]:
    """Return the directories, files and symlinks to pack, parents first.

    Options must already be validated with :func:`normalise_selection`.
    Paths matching ``default_excludes`` are left out and, if ``skipped`` is
    given, recorded there (directories with a trailing ``/``).

    This is not a generator: option errors, the git queries, "--include
    matched nothing" and (for ``tracked_only``) the file list are raised or
    computed by the call itself, so callers can call it before they open, and
    truncate, the output.
    """
    output_path = output_path.resolve()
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
                entry
                for entry in tracked_paths(
                    root,
                    exclude_patterns=exclude_patterns,
                    output_path=output_path,
                    default_excludes=default_excludes,
                    skipped=skipped,
                )
                if selected(entry[0])
            ),
            key=itemgetter(0),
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
        output_path=output_path,
        include_git=include_git,
        exclude_patterns=exclude_patterns,
        ignored=ignored,
        start=start,
        default_excludes=default_excludes,
        skipped=skipped,
        staging_dirs=staging_dirs,
    )
    if include_patterns:
        walked = (entry for entry in walked if matches_any(entry[0], include_patterns))
        # Take the first match now, so "matched nothing" is reported by this
        # call, before the caller opens the output.
        first = next(walked, None)
        if first is None:
            raise ValueError(no_match_message(include_patterns, subdir, tracked=False))
        walked = itertools.chain([first], walked)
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


def is_staging_dir(path: str | Path, staging_dirs: Sequence[Path]) -> bool:
    """True if ``path`` is a staging directory :func:`atomic_output` created
    for this run, so a pack written inside its own source tree does not pick
    up its own half-written output."""
    for staging in staging_dirs:
        if os.path.basename(path) == staging.name:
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
    regular = existing is not None and stat.S_ISREG(existing.st_mode)
    if regular and not os.access(target, os.W_OK):
        # Renaming would replace a read-only file that opening refuses to touch.
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(target))

    temp_dir: Path | None = None
    if existing is None or regular:
        try:
            temp_dir = Path(
                tempfile.mkdtemp(prefix=f".{target.name}.flat-pack-", dir=target.parent)
            )
        except OSError:
            pass  # e.g. a read-only directory holding a writable file: write in place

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


@contextlib.contextmanager
def open_output(
    output_path: Path,
    compression: str,
    staging_dirs: list[Path] | None = None,
) -> Iterator[TextIO]:
    """Open an archive or export for writing through :func:`atomic_output`.

    Compression is chosen from ``output_path`` as given, not from a symlink's
    target or the staging file.
    """
    compression = resolve_compression(output_path, compression)
    with atomic_output(output_path, staging_dirs) as write_path:
        with open_archive_for_write(write_path, compression=compression) as handle:
            yield handle


def _deprecated_default(name: str, value: T | None, old: T, new: T) -> T:
    """``value``, or ``old`` with a DeprecationWarning that 1.0 will use ``new``."""
    if value is not None:
        return value
    warnings.warn(
        f"build_archive(): {name} defaults to {old!r} but will default to {new!r} "
        f"in 1.0; pass {name} explicitly",
        DeprecationWarning,
        stacklevel=4,  # past this helper, build_archive and warn_positional
    )
    return old


def archive_header(
    root: Path,
    source_label: str,
    tracked_only: bool,
    format_version: int,
    chunk_size: int,
    text_encoding: str,
    subdir: str | None,
) -> dict[str, object]:
    header: dict[str, object] = {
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
    return header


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
    text_encoding = _deprecated_default("text_encoding", text_encoding, "base64", "auto")
    respect_gitignore = _deprecated_default("respect_gitignore", respect_gitignore, False, True)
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

    header = archive_header(
        root, source_label, tracked_only, format_version, chunk_size, text_encoding, subdir
    )

    file_count = dir_count = symlink_count = chunk_count = byte_count = 0

    # Validate the selection (including "--include matched nothing") before
    # touching the output, so a rejected command never truncates or removes an
    # existing file. The walk itself is lazy: it skips the staging directory
    # atomic_output adds to this list.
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

    # Written to a staging file that replaces the output only once complete,
    # so a failed or interrupted pack leaves an existing archive untouched.
    with open_output(output_path, compression, staging_dirs) as handle:
        # Large files' chunk records are spooled into the staging directory:
        # on the output's file system, and removed with it.
        spool_dir = staging_dirs[0] if staging_dirs else None
        emit_json_line(handle, header)

        for rel, path, kind in paths:
            rel = checked_rel(rel, path)
            if kind == SYMLINK:
                emit_json_line(handle, symlink_record(path, rel))
                symlink_count += 1
            elif kind == DIR:
                emit_json_line(handle, dir_record(path, rel))
                dir_count += 1
            else:
                check_secret(rel, fail_on_secrets)
                chunks, size = emit_file_records(
                    handle,
                    path,
                    rel,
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

        entry_count = file_count + dir_count + symlink_count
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


@run_main
def main() -> int:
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
        options: dict[str, Any] = {
            "root": root,
            "output_path": output_path,
            "source_label": args.source,
            "tracked_only": args.tracked_only,
            "include_git": args.include_git,
            "exclude_patterns": args.exclude,
            "max_file_bytes": args.max_file_bytes,
            "compression": args.compress,
            "respect_gitignore": args.respect_gitignore,
            "fail_on_secrets": args.fail_on_secrets,
            "include_patterns": args.include,
            "subdir": args.subdir,
        }
        if args.output_format == "markdown":
            from .markdown import build_markdown

            entries, files = build_markdown(**options, default_excludes=args.default_excludes)
            kind = "markdown, "
        else:
            entries, files = build_archive(
                **options,
                format_version=int(args.format_version),
                chunk_size=args.chunk_size,
                text_encoding=args.text_encoding,
            )
            kind = ""
    finally:
        if temp_dir is not None:
            if args.keep_clone:
                print(f"kept clone at {temp_dir}", file=sys.stderr)
            else:
                shutil.rmtree(temp_dir, ignore_errors=True)

    print(f"wrote {output_path} ({kind}{entries} entries, {files} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
