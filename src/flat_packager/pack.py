"""Pack a repository tree into one flat text archive."""

from __future__ import annotations

import argparse
import base64
import errno
import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import warnings
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO, TypeVar
from urllib.parse import urlsplit

from ._deprecation import warn_positional
from ._output import open_output
from ._read import checked_blocks, open_source_file, read_exactly, validate_regular_file
from ._selection import DIR, SYMLINK, checked_rel, normalise_selection, select_paths
from ._terminal import run_main
from .archive import (
    ARCHIVE_KIND,
    ARCHIVE_VERSION,
    DEFAULT_CHUNK_SIZE,
    archive_path_parts,
    emit_json_line,
    encode_json_line_with_content,
)
from .secret_files import check_secret
from .text_encoding import TEXT_ENCODING_CHOICES, bytes_look_like_utf8_text, is_text_candidate

T = TypeVar("T")

# Text files up to this size may be stored inline as UTF-8; larger files are
# always chunked so packing never holds a large file in memory.
DEFAULT_MAX_INLINE_TEXT_BYTES = 4 * 1024 * 1024
# Chunk records for one file are buffered in memory up to this size, then on disk.
_SPOOL_MEMORY_BYTES = 4 * 1024 * 1024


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


def _source_label(source: str, root: Path | None = None) -> str:
    """Keep the repository identity, never URL userinfo, query or fragment."""
    # Strip whole queries: even an unfamiliar parameter can carry a token.
    base = source.partition("?")[0].partition("#")[0]
    if "://" in base or base.startswith("//"):
        try:
            url = urlsplit(base)
        except ValueError:
            # Invalid authorities (e.g. unmatched IPv6 brackets) may contain secrets.
            return "remote"
        if url.netloc or url.scheme == "file":
            host = url.netloc.rpartition("@")[2]  # retain brackets and port
            return url._replace(netloc=host).geturl()
        if url.scheme:
            return "remote"
    # Local directories can also start with gh: or look like scp remotes.
    if root is not None and Path(source).absolute() == root.absolute():
        return source
    if base.startswith((GITHUB_PREFIX, "git@")):
        return base
    # Other scp-like remotes can specify a private SSH username.
    authority, colon, _ = base.partition(":")
    if colon and "@" in authority and "/" not in authority and "\\" not in authority:
        return base.partition("@")[2]
    return source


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
            raise SystemExit(f"expected gh:owner/repo, got: {_source_label(source)}")
        owner, repo = shorthand
        return f"https://github.com/{owner}/{repo.removesuffix('.git')}.git"
    if source.startswith(("http://", "https://", "ssh://", "git@")) or source.endswith(".git"):
        return source
    return None


def repo_name_from_source(source: str) -> str:
    """Derive a directory name for a remote clone from its URL or owner/repo."""
    if "://" in source:
        repo_path = urlsplit(source).path
    elif ":" in source and "/" not in source.split(":", 1)[0]:
        # An scp-like label can omit the SSH username: host:repo.git.
        repo_path = source.split(":", 1)[1]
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
    label = _source_label(source)
    try:
        local = path.exists()
    except OSError as exc:
        # A long token can exceed filesystem limits even for a valid URL.
        if label == source:
            raise
        if exc.errno != errno.ENAMETOOLONG:
            raise SystemExit(f"cannot check source {label}: {exc.strerror}") from None
        local = False
    if local:
        if branch is not None:
            raise SystemExit("--branch can only be used with remote git repositories")
        return path.resolve(), None

    url = clone_url(source)
    if url is None:
        if github_shorthand(source) is not None:
            raise SystemExit(
                f"source does not exist: {label} "
                f"(to pack the GitHub repository, use {GITHUB_PREFIX}{label})"
            )
        raise SystemExit(f"source does not exist and does not look like a git repo: {label}")

    clone_label = _source_label(url)
    temp_dir = tempfile.mkdtemp(prefix="repo-flat-clone-")
    clone_path = Path(temp_dir) / repo_name_from_source(clone_label)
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
        try:
            # Git can echo a credential-bearing URL on either stream.
            stream = subprocess.DEVNULL if clone_label != url else None
            subprocess.run(command, check=True, env=env, stdout=stream, stderr=stream)
        except FileNotFoundError as exc:
            raise SystemExit("git is required to clone remote repositories") from exc
        except subprocess.CalledProcessError as exc:
            raise SystemExit(f"git clone failed with exit code {exc.returncode}") from None
    except BaseException:
        # Including Ctrl-C: the caller only removes the clone once it has it.
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    return clone_path.resolve(), temp_dir


def symlink_record(path: str | Path, rel: str) -> dict[str, object]:
    metadata = os.lstat(path)
    mode = stat.S_IMODE(metadata.st_mode)

    return {
        "type": "symlink",
        "path": rel,
        "mode": mode,
        "target": os.readlink(path),
    }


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
        "source": _source_label(source_label, root),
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
    root-relative archive paths. An existing regular file is replaced by
    rename after packing succeeds. If staging beside it fails, the archive
    is staged in the system temporary directory instead. Interrupting the
    final copy in that case can leave a partial archive.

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

    with open_output(output_path, compression, staging_dirs) as handle:
        # Keep large files' chunk records with the staged archive for cleanup.
        spool_dir = staging_dirs[0] if staging_dirs else None
        emit_json_line(handle, header)

        for rel, path, kind in paths:
            rel = checked_rel(rel, path)
            archive_path_parts(rel)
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
