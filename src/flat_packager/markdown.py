"""One-way Markdown export of a repository, for reading (e.g. as LLM context).

This is an alternative output of ``flat-pack`` (``--output-format markdown``).
It shares path selection with the JSONL archive but cannot be restored: it
holds a file tree, the bodies of readable text files in fenced code blocks,
and one-line summaries of binary or large files.
"""

from __future__ import annotations

import codecs
import hashlib
import os
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import TextIO

from .archive import MARKDOWN_MARKER, open_archive_for_write, resolve_compression
from .pack import (
    DEFAULT_MAX_INLINE_TEXT_BYTES,
    atomic_output,
    changed_while_packing,
    ensure_unchanged,
    normalise_selection,
    open_source_file,
    read_up_to,
    safe_relative_path,
    select_paths,
    validate_regular_file,
    warn,
)
from .secret_files import looks_like_secret
from .text_encoding import bytes_look_like_utf8_text

# Noise that rarely helps a reader: lockfiles, dependencies, build output,
# minified assets and caches. Only used for Markdown output.
DEFAULT_MARKDOWN_EXCLUDES = (
    "package-lock.json",
    "npm-shrinkwrap.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "bun.lockb",
    "poetry.lock",
    "Pipfile.lock",
    "uv.lock",
    "pdm.lock",
    "Cargo.lock",
    "Gemfile.lock",
    "composer.lock",
    "go.sum",
    "node_modules",
    "bower_components",
    "vendor",
    ".venv",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    "dist",
    "build",
    "*.min.js",
    "*.min.css",
    "*.map",
    "*.pyc",
    ".DS_Store",
)

LANGUAGES = {
    ".bash": "bash",
    ".c": "c",
    ".cc": "cpp",
    ".cfg": "ini",
    ".cpp": "cpp",
    ".cs": "csharp",
    ".css": "css",
    ".csv": "csv",
    ".go": "go",
    ".h": "c",
    ".hpp": "cpp",
    ".html": "html",
    ".ini": "ini",
    ".java": "java",
    ".js": "javascript",
    ".json": "json",
    ".jsx": "jsx",
    ".kt": "kotlin",
    ".lua": "lua",
    ".md": "markdown",
    ".mjs": "javascript",
    ".php": "php",
    ".pl": "perl",
    ".py": "python",
    ".pyi": "python",
    ".rb": "ruby",
    ".rs": "rust",
    ".rst": "rst",
    ".scala": "scala",
    ".scss": "scss",
    ".sh": "bash",
    ".sql": "sql",
    ".svg": "xml",
    ".swift": "swift",
    ".toml": "toml",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".xml": "xml",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".zsh": "bash",
}
FILENAME_LANGUAGES = {
    "Dockerfile": "dockerfile",
    "Makefile": "makefile",
    "GNUmakefile": "makefile",
    "CMakeLists.txt": "cmake",
}

_SNIFF_BYTES = 64 * 1024
_HASH_BLOCK_BYTES = 1024 * 1024


def language_for(rel: str) -> str:
    name = PurePosixPath(rel).name
    if name in FILENAME_LANGUAGES:
        return FILENAME_LANGUAGES[name]
    return LANGUAGES.get(PurePosixPath(rel).suffix.lower(), "text")


def fence_for(text: str) -> str:
    """A backtick fence longer than any backtick run in ``text``."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def code_span(text: str) -> str:
    ticks = "`" * (max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{ticks}{pad}{text}{pad}{ticks}"


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{size} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"  # pragma: no cover


@dataclass
class Entry:
    rel: str
    kind: str  # "dir", "file" or "symlink"
    path: Path
    target: str = ""


def render_tree(root_name: str, entries: list[Entry]) -> list[str]:
    tree: dict = {}

    def node_for(parts: tuple[str, ...]) -> dict:
        node = tree
        for part in parts:
            node = node.setdefault(part + "/", {})
        return node

    for entry in entries:
        parts = tuple(entry.rel.split("/"))
        if entry.kind == "dir":
            node_for(parts)
        else:
            label = parts[-1] + (f" -> {entry.target}" if entry.kind == "symlink" else "")
            node_for(parts[:-1])[label] = None

    lines = [f"{root_name}/"]

    def walk(node: dict, prefix: str) -> None:
        dirs = sorted((k for k in node if node[k] is not None), key=str.lower)
        files = sorted((k for k in node if node[k] is None), key=str.lower)
        children = dirs + files
        for index, name in enumerate(children):
            last = index == len(children) - 1
            lines.append(f"{prefix}{'└── ' if last else '├── '}{name}")
            if node[name] is not None:
                walk(node[name], prefix + ("    " if last else "│   "))

    walk(tree, "")
    return lines


def git_commit(root: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--verify", "-q", "HEAD"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        return None
    commit = result.stdout.decode("ascii", errors="replace").strip()
    return commit if result.returncode == 0 and commit else None


def looks_like_text_prefix(block: bytes) -> bool:
    if b"\x00" in block:
        return False
    try:
        codecs.getincrementaldecoder("utf-8")().decode(block, final=False)
    except UnicodeDecodeError:
        return False
    return True


def write_file_body(
    handle: TextIO,
    root: Path,
    entry: Entry,
    max_file_bytes: int | None,
    max_inline_text_bytes: int,
) -> tuple[str | None, int]:
    """Write a fenced body, or return a summary line for an omitted file."""
    rel = entry.rel
    fd = open_source_file(entry.path, rel)
    try:
        before = os.fstat(fd)
        validate_regular_file(before, rel, max_file_bytes)
        expected = before.st_size

        if expected <= max_inline_text_bytes:
            content = read_up_to(fd, expected + 1)
            if len(content) != expected:
                raise changed_while_packing(rel)
            ensure_unchanged(fd, before, rel)
            if bytes_look_like_utf8_text(content):
                text = content.decode("utf-8")
                fence = fence_for(text)
                if text and not text.endswith("\n"):
                    text += "\n"
                handle.write(
                    f"### {code_span(rel)}\n\n{fence}{language_for(rel)}\n{text}{fence}\n\n"
                )
                return None, expected
            content_sha = hashlib.sha256(content).hexdigest()
            return f"- {code_span(rel)}: binary, {expected} bytes, sha256 `{content_sha}`", expected

        digest = hashlib.sha256()
        first = read_up_to(fd, _SNIFF_BYTES)
        kind = "text" if looks_like_text_prefix(first) else "binary"
        digest.update(first)
        total = len(first)
        while True:
            block = read_up_to(fd, _HASH_BLOCK_BYTES)
            if not block:
                break
            total += len(block)
            if total > expected:
                raise changed_while_packing(rel)
            digest.update(block)
        if total != expected:
            raise changed_while_packing(rel)
        ensure_unchanged(fd, before, rel)
        reason = (
            f"text, larger than {human_size(max_inline_text_bytes)}" if kind == "text" else "binary"
        )
        return (
            f"- {code_span(rel)}: {reason}, {expected} bytes, sha256 `{digest.hexdigest()}`",
            expected,
        )
    finally:
        os.close(fd)


def build_markdown(
    root: Path,
    output_path: Path,
    source_label: str,
    tracked_only: bool,
    include_git: bool,
    exclude_patterns: list[str],
    max_file_bytes: int | None,
    *,
    compression: str = "auto",
    respect_gitignore: bool = False,
    fail_on_secrets: bool = False,
    include_patterns: list[str] | None = None,
    subdir: str | None = None,
    default_excludes: bool = True,
    max_inline_text_bytes: int = DEFAULT_MAX_INLINE_TEXT_BYTES,
) -> tuple[int, int]:
    """Write a one-way Markdown export of ``root``; return (entries, files)."""
    from . import __version__

    include_patterns, subdir = normalise_selection(root, exclude_patterns, include_patterns, subdir)
    if max_inline_text_bytes < 0:
        raise ValueError("max_inline_text_bytes must not be negative")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    skipped: set[str] = set()
    entries: list[Entry] = []
    # Validate the selection before touching the output, so a rejected
    # command never truncates or removes an existing file.
    paths = select_paths(
        root,
        output_path,
        tracked_only=tracked_only,
        include_git=include_git,
        exclude_patterns=exclude_patterns,
        respect_gitignore=respect_gitignore,
        include_patterns=include_patterns,
        subdir=subdir,
        default_excludes=DEFAULT_MARKDOWN_EXCLUDES if default_excludes else (),
        skipped=skipped,
    )
    # Collect everything (including --fail-on-secrets and no-match errors)
    # before opening, so a refused export leaves an existing file untouched.
    for path in paths:
        rel = safe_relative_path(root, path)
        if path.is_symlink():
            entries.append(Entry(rel, "symlink", path, os.readlink(path)))
        elif path.is_dir():
            entries.append(Entry(rel, "dir", path))
        else:
            if looks_like_secret(rel):
                if fail_on_secrets:
                    raise ValueError(
                        f"refusing to pack likely secret file: {rel} "
                        "(exclude it with --exclude, or drop --fail-on-secrets)"
                    )
                warn(f"packing likely secret file: {rel}")
            entries.append(Entry(rel, "file", path))

    if include_patterns and not entries:
        raise ValueError(f"--include patterns matched nothing: {include_patterns}")

    # Write to a staging file that replaces the output only once complete, so
    # a failed or interrupted export leaves an existing file untouched.
    # Chosen from the path asked for, not a symlink's target or the staging file.
    compression = resolve_compression(output_path, compression)
    with atomic_output(output_path) as write_path:
        with open_archive_for_write(write_path, compression=compression) as handle:
            files = [entry for entry in entries if entry.kind == "file"]
            handle.write(f"{MARKDOWN_MARKER}: one-way, cannot be restored with flat-unpack -->\n")
            handle.write(f"# {root.name}\n\n")
            handle.write(f"- Source: {code_span(source_label)}\n")
            if subdir is not None:
                handle.write(f"- Subdirectory: {code_span(subdir)}\n")
            commit = git_commit(root)
            if commit:
                handle.write(f"- Commit: `{commit}`\n")
            created = datetime.now(timezone.utc).isoformat(timespec="seconds")
            handle.write(f"- Packed: {created} by flat-pack {__version__}\n")
            handle.write(f"- Files: {len(files)}\n\n")

            handle.write("## File tree\n\n```text\n")
            for line in render_tree(root.name, entries):
                handle.write(line + "\n")
            handle.write("```\n\n## Files\n\n")

            omitted: list[str] = []
            for entry in files:
                summary, _size = write_file_body(
                    handle, root, entry, max_file_bytes, max_inline_text_bytes
                )
                if summary is not None:
                    omitted.append(summary)

            if omitted:
                handle.write("## Binary files and large files (not included)\n\n")
                handle.write("\n".join(omitted) + "\n\n")
            if skipped:
                handle.write("## Skipped by default excludes\n\n")
                handle.write(
                    "Lockfiles, dependencies, build output and minified files are "
                    "left out of Markdown exports. Use `--no-default-excludes` to "
                    "include them.\n\n"
                )
                handle.write("\n".join(f"- {code_span(rel)}" for rel in sorted(skipped)) + "\n")

    return len(entries), len(files)
