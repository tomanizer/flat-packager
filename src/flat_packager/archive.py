"""Shared archive constants and helpers."""

from __future__ import annotations

import gzip
import json
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any, TextIO

ARCHIVE_KIND = "repo-flat-archive"
ARCHIVE_VERSION = 2
SUPPORTED_ARCHIVE_VERSIONS = {1, 2}
DEFAULT_CHUNK_SIZE = 1024 * 1024
# First line of a one-way Markdown export (flat-pack --output-format markdown).
MARKDOWN_MARKER = "<!-- flat-pack markdown export"


def archive_path_parts(rel_path: str) -> tuple[str, ...]:
    """Check the platform-independent path rules for both archive formats."""
    if not isinstance(rel_path, str):
        raise ValueError(f"archive path must be a string: {rel_path!r}")
    if "\x00" in rel_path:
        raise ValueError(f"archive path contains NUL byte: {rel_path!r}")
    if "\\" in rel_path:
        raise ValueError(f"archive path contains unsupported backslash: {rel_path!r}")
    if rel_path in ("", ".") or rel_path.startswith("/"):
        raise ValueError(f"unsafe archive path: {rel_path}")

    parts = tuple(rel_path.split("/"))
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"unsafe archive path: {rel_path}")
    return parts


def detect_archive_compression(path: Path) -> str:
    try:
        with path.open("rb") as handle:
            if handle.read(2) == b"\x1f\x8b":
                return "gzip"
    except FileNotFoundError:
        pass
    return "none"


def should_compress(path: Path, compression: str) -> bool:
    if compression == "gzip":
        return True
    if compression == "none":
        return False
    if compression == "auto":
        return path.suffix == ".gz"
    raise ValueError(f"unsupported compression mode: {compression}")


def resolve_compression(path: Path, compression: str) -> str:
    """``"gzip"`` or ``"none"``: what ``compression`` means for ``path``."""
    return "gzip" if should_compress(path, compression) else "none"


def open_archive_for_write(
    path: Path,
    compression: str = "auto",
) -> TextIO:
    if should_compress(path, compression):
        # Level 6, as the gzip command uses: several times faster than
        # Python's default of 9 for about 1% larger archives.
        return gzip.open(path, "wt", compresslevel=6, encoding="utf-8", newline="\n")
    return path.open("w", encoding="utf-8", newline="\n")


def open_archive_for_read(path: Path) -> TextIO:
    if detect_archive_compression(path) == "gzip":
        return gzip.open(path, "rt", encoding="utf-8")
    return path.open("r", encoding="utf-8")


def encode_json_line(payload: dict[str, object]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n"


def encode_json_line_with_content(payload: dict[str, object], content: str) -> str:
    """``encode_json_line({**payload, "content": content})`` for base64 ``content``.

    Base64 never needs JSON escaping, so the (possibly megabytes long) string
    is not scanned again. With sorted keys "content" comes first, as every
    other key of file and chunk records sorts after it.
    """
    assert payload and min(payload) > "content"
    return '{"content":"' + content + '",' + encode_json_line(payload)[1:]


def emit_json_line(handle: TextIO, payload: dict[str, object]) -> None:
    handle.write(encode_json_line(payload))


def _lines(handle: TextIO, archive_path: Path) -> Iterator[str]:
    """Lines of ``handle``, reporting a damaged gzip stream as a ValueError."""
    try:
        yield from handle
    except (EOFError, zlib.error, gzip.BadGzipFile) as exc:
        raise ValueError(
            f"{archive_path}: compressed archive is truncated or corrupt ({exc})"
        ) from exc


def read_json_lines(archive_path: Path) -> Iterator[tuple[int, dict[str, Any]]]:
    with open_archive_for_read(archive_path) as handle:
        for line_number, line in enumerate(_lines(handle, archive_path), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            if line_number == 1 and stripped.startswith(MARKDOWN_MARKER):
                raise ValueError(
                    f"{archive_path} is a flat-pack Markdown export "
                    "(--output-format markdown); it is one-way and cannot be restored, "
                    "inspected or verified"
                )
            try:
                payload = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"line {line_number}: invalid JSON: {exc}") from exc
            if not isinstance(payload, dict):
                raise ValueError(f"line {line_number}: archive record must be an object")
            yield line_number, payload
