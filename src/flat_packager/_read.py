"""Read a source file once, failing if it changes while it is read."""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Iterator
from pathlib import Path

_READ_BLOCK_BYTES = 1024 * 1024


_SOURCE_OPEN_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_BINARY", 0)
)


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
