"""Write an archive or export so that a failure never destroys an existing file."""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import stat
import tempfile
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import TextIO

from .archive import open_archive_for_write, resolve_compression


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

    If a writable file has a read-only parent, stage elsewhere and copy
    into the file only after packing succeeds. This final copy is not atomic.
    Devices and FIFOs are written directly.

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

    copy_in_place = False
    temp_dir: Path | None = None
    if existing is None or regular:
        try:
            temp_dir = Path(
                tempfile.mkdtemp(prefix=f".{target.name}.flat-pack-", dir=target.parent)
            )
        except OSError:
            if regular:
                # An invalid entry can be discovered late in the walk.
                # Do not truncate the previous output before validating it.
                temp_dir = Path(tempfile.mkdtemp(prefix="flat-pack-"))
                copy_in_place = True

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
        if copy_in_place and existing is not None:
            # Check the open descriptor before truncating in case the target
            # was replaced while packing. Never create a replacement here.
            flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            with temp_path.open("rb") as src, os.fdopen(os.open(target, flags), "wb") as dest:
                if not os.path.samestat(existing, os.fstat(dest.fileno())):
                    raise OSError(f"output changed while packing: {target}")
                dest.truncate()
                shutil.copyfileobj(src, dest)
            return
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
