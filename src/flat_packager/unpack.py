"""Rebuild a repository tree from a flat text archive."""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import os
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ._deprecation import warn_positional
from ._terminal import print_error, run_main
from .archive import ARCHIVE_KIND, SUPPORTED_ARCHIVE_VERSIONS, read_json_lines
from .content import file_content_bytes, validate_inline_file_record

ArchiveRecord = tuple[int, dict[str, Any]]

O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
O_BINARY = getattr(os, "O_BINARY", 0)
IS_WINDOWS = os.name == "nt"
WINDOWS_FORBIDDEN_CHARS = frozenset('<>:"|?*')
WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"{prefix}{suffix}" for prefix in ("COM", "LPT") for suffix in "123456789\u00b9\u00b2\u00b3"}
)
PERMISSION_BITS = 0o777
ALL_MODE_BITS = 0o7777


@dataclass
class ActiveFile:
    path: str
    expected_chunks: int
    expected_size: int
    expected_sha256: str
    seen_chunks: int = 0
    seen_size: int = 0
    hasher: Any = field(default_factory=hashlib.sha256)
    handle: Any | None = None
    target: Path | None = None
    mode: int | None = None


@dataclass
class ArchiveManifest:
    header: dict[str, Any]
    version: int
    records: list[ArchiveRecord]
    entries: int
    files: int
    dirs: int
    symlinks: int
    chunks: int
    bytes: int


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Restore a repository tree from a flat text archive."
    )
    parser.add_argument("archive", help="Flat text archive created by flat-pack.")
    parser.add_argument("output_dir", help="Directory to create or restore into.")
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help=(
            "Replace an existing output directory. Its current contents are "
            "deleted, not merged. Refused for your home directory, the current "
            "directory (or one containing it) and a directory containing the archive."
        ),
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Validate archive structure and hashes without writing files.",
    )
    parser.add_argument(
        "--no-symlinks",
        action="store_true",
        help="Restore symlinks as small text files containing their target path.",
    )
    parser.add_argument(
        "--preserve-special-bits",
        action="store_true",
        help=(
            "Restore setuid, setgid, and sticky mode bits. By default only "
            "read/write/execute permission bits are restored."
        ),
    )
    return parser.parse_args()


def absolute_path(path: Path) -> Path:
    expanded = path.expanduser()
    if expanded.is_absolute():
        return expanded
    return Path.cwd() / expanded


def path_exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def safe_relative_parts(rel_path: str) -> tuple[str, ...]:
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
    if IS_WINDOWS:
        for part in parts:
            reason = windows_unsafe_reason(part)
            if reason is not None:
                raise ValueError(f"unsafe archive path on Windows ({reason}): {rel_path}")
    return parts


def windows_unsafe_reason(part: str) -> str | None:
    """Why ``part`` cannot be restored safely on Windows, or None if it can.

    ``:`` makes a drive-relative path (``D:x``) or an NTFS alternate data
    stream (``file:stream``); device names such as ``NUL`` or ``aux.py``
    address devices instead of files; trailing dots and spaces are silently
    stripped, so ``name.`` would become ``name``.
    """
    bad = sorted({char for char in part if char in WINDOWS_FORBIDDEN_CHARS or ord(char) < 32})
    if bad:
        return "forbidden character " + ", ".join(repr(char) for char in bad)
    if part.endswith((".", " ")):
        return "trailing dot or space"
    if part.split(".", 1)[0].rstrip(" ").upper() in WINDOWS_RESERVED_NAMES:
        return "reserved device name"
    return None


def join_component(parent: Path, part: str) -> Path:
    """Join one validated component, refusing joins that leave ``parent``.

    Platform-independent second layer: on Windows a component such as ``D:x``
    would replace ``parent`` with a drive-relative path instead of extending it.
    """
    joined = parent / part
    if joined.parent != parent or joined.name != part:
        raise ValueError(f"{part!r}: path component does not stay inside {parent}")
    return joined


def ensure_safe_dir(root: Path, parts: tuple[str, ...]) -> Path:
    """Create ``root/parts`` one component at a time without following symlinks.

    Every existing component must be a real directory. This keeps writes inside
    ``root`` even when an archive tries to route a path through a symlink,
    including through case-insensitive name collisions.
    """
    current = root
    for index, part in enumerate(parts):
        current = join_component(current, part)
        try:
            metadata = os.lstat(current)
        except FileNotFoundError:
            os.mkdir(current)
            continue
        rel = "/".join(parts[: index + 1])
        if stat.S_ISLNK(metadata.st_mode):
            raise ValueError(f"{rel}: refusing to write through symlink")
        if not stat.S_ISDIR(metadata.st_mode):
            raise ValueError(f"{rel}: path component is not a directory")
    return current


def create_new_file(root: Path, rel_path: str) -> tuple[Any, Path]:
    """Create a new file inside ``root``; never follow or replace existing entries."""
    parts = safe_relative_parts(rel_path)
    parent = ensure_safe_dir(root, parts[:-1])
    target = join_component(parent, parts[-1])
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW | O_BINARY
    try:
        fd = os.open(target, flags, 0o666)
    except FileExistsError as exc:
        raise ValueError(
            f"{rel_path}: output path already exists (case-insensitive name collision?)"
        ) from exc
    return os.fdopen(fd, "wb"), target


def apply_file_mode(handle: Any, target: Path, mode: int | None) -> None:
    if mode is None:
        return
    # Flush buffered content first: a later write by an unprivileged process
    # makes the kernel clear setuid/setgid, undoing --preserve-special-bits.
    handle.flush()
    if hasattr(os, "fchmod"):
        os.fchmod(handle.fileno(), mode)
    else:
        os.chmod(target, mode)


def write_new_file(root: Path, rel_path: str, content: bytes, mode: int | None) -> None:
    handle, target = create_new_file(root, rel_path)
    with handle:
        handle.write(content)
        apply_file_mode(handle, target, mode)


def validate_header(line_number: int, payload: dict[str, Any]) -> int:
    if payload.get("type") != ARCHIVE_KIND:
        raise ValueError(f"line {line_number}: not a {ARCHIVE_KIND} archive")
    version = payload.get("version")
    if version not in SUPPORTED_ARCHIVE_VERSIONS:
        raise ValueError(f"line {line_number}: unsupported archive version {version}")
    return int(version)


def record_path(record: dict[str, Any]) -> str:
    path = record.get("path")
    if not isinstance(path, str):
        raise ValueError("record path must be a string")
    safe_relative_parts(path)
    return path


def validate_mode(record: dict[str, Any]) -> None:
    mode = record.get("mode")
    if mode is None:
        return
    if not isinstance(mode, int) or mode < 0 or mode > 0o7777:
        raise ValueError(f"{record.get('path')}: invalid mode {mode!r}")


def mode_from_record(
    record: dict[str, Any],
    preserve_special_bits: bool = False,
) -> int | None:
    mode = record.get("mode")
    if not isinstance(mode, int):
        return None
    return mode & (ALL_MODE_BITS if preserve_special_bits else PERMISSION_BITS)


def decode_base64(path: str, content: Any) -> bytes:
    if not isinstance(content, str):
        raise ValueError(f"{path}: content must be a base64 string")
    try:
        return base64.b64decode(content.encode("ascii"), validate=True)
    except (UnicodeEncodeError, binascii.Error) as exc:
        raise ValueError(f"{path}: invalid base64 content") from exc


def process_inline_file(
    record: dict[str, Any],
    write_root: Path | None,
    preserve_special_bits: bool = False,
) -> int:
    path = record_path(record)
    validate_mode(record)
    expected_size = validate_inline_file_record(record)
    content = file_content_bytes(path, record)

    if write_root is not None:
        write_new_file(write_root, path, content, mode_from_record(record, preserve_special_bits))

    return expected_size


def process_file_v1(
    record: dict[str, Any],
    write_root: Path | None,
    preserve_special_bits: bool = False,
) -> int:
    return process_inline_file(record, write_root, preserve_special_bits)


def start_active_file(
    record: dict[str, Any],
    write_root: Path | None,
    preserve_special_bits: bool = False,
) -> ActiveFile | None:
    path = record_path(record)
    validate_mode(record)
    if record.get("encoding") != "base64-chunks":
        raise ValueError(f"{path}: unsupported encoding {record.get('encoding')}")

    expected_size = record.get("size")
    if not isinstance(expected_size, int) or expected_size < 0:
        raise ValueError(f"{path}: invalid size {expected_size!r}")
    expected_chunks = record.get("chunks")
    if not isinstance(expected_chunks, int) or expected_chunks < 0:
        raise ValueError(f"{path}: invalid chunks count {expected_chunks!r}")
    expected_sha256 = record.get("sha256")
    if not isinstance(expected_sha256, str) or expected_sha256 == "":
        raise ValueError(f"{path}: sha256 must be a non-empty string")

    mode = mode_from_record(record, preserve_special_bits)
    if expected_chunks == 0:
        if expected_size != 0:
            raise ValueError(f"{path}: zero chunks with non-zero size")
        if hashlib.sha256(b"").hexdigest() != expected_sha256:
            raise ValueError(f"{path}: sha256 mismatch")
        if write_root is not None:
            write_new_file(write_root, path, b"", mode)
        return None

    handle = None
    target = None
    if write_root is not None:
        handle, target = create_new_file(write_root, path)

    return ActiveFile(
        path=path,
        expected_chunks=expected_chunks,
        expected_size=expected_size,
        expected_sha256=expected_sha256,
        handle=handle,
        target=target,
        mode=mode,
    )


def process_chunk_record(
    record: dict[str, Any],
    active: ActiveFile | None,
) -> ActiveFile | None:
    if active is None:
        raise ValueError("chunk record is not attached to a file")

    path = record_path(record)
    if path != active.path:
        raise ValueError(f"chunk path {path!r} does not match open file {active.path!r}")
    index = record.get("index")
    if index != active.seen_chunks:
        raise ValueError(f"{path}: chunk index mismatch, expected {active.seen_chunks}")

    chunk = decode_base64(path, record.get("content"))
    expected_size = record.get("size")
    if not isinstance(expected_size, int) or expected_size < 0:
        raise ValueError(f"{path}: invalid chunk size {expected_size!r}")
    if len(chunk) != expected_size:
        raise ValueError(f"{path}: chunk size mismatch")

    chunk_digest = record.get("sha256")
    if chunk_digest is not None and hashlib.sha256(chunk).hexdigest() != chunk_digest:
        raise ValueError(f"{path}: chunk sha256 mismatch")

    active.hasher.update(chunk)
    if active.handle is not None:
        active.handle.write(chunk)
    active.seen_chunks += 1
    active.seen_size += len(chunk)
    if active.seen_chunks < active.expected_chunks:
        return active

    if active.seen_size != active.expected_size:
        raise ValueError(f"{path}: size mismatch")
    if active.hasher.hexdigest() != active.expected_sha256:
        raise ValueError(f"{path}: sha256 mismatch")

    if active.handle is not None:
        assert active.target is not None
        apply_file_mode(active.handle, active.target, active.mode)
        active.handle.close()
    return None


def process_dir_record(
    record: dict[str, Any],
    write_root: Path | None,
    dir_modes: list[tuple[Path, int]],
    preserve_special_bits: bool = False,
) -> None:
    path = record_path(record)
    validate_mode(record)
    if write_root is None:
        return

    target = ensure_safe_dir(write_root, safe_relative_parts(path))
    mode = mode_from_record(record, preserve_special_bits)
    if mode is not None:
        dir_modes.append((target, mode))


def process_symlink_record(
    record: dict[str, Any],
    write_root: Path | None,
    no_symlinks: bool,
) -> None:
    path = record_path(record)
    validate_mode(record)
    target = record.get("target")
    if not isinstance(target, str) or target == "":
        raise ValueError(f"{path}: symlink target must be a non-empty string")
    if "\x00" in target:
        raise ValueError(f"{path}: symlink target contains NUL byte")

    if write_root is None:
        return

    if no_symlinks:
        write_new_file(write_root, path, (target + "\n").encode("utf-8"), None)
        return
    parts = safe_relative_parts(path)
    output_target = join_component(ensure_safe_dir(write_root, parts[:-1]), parts[-1])
    try:
        os.symlink(target, output_target)
    except FileExistsError as exc:
        raise ValueError(
            f"{path}: output path already exists (case-insensitive name collision?)"
        ) from exc


def logical_record(record: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in record.items() if key != "content"}


def check_path_ancestry(
    path: str,
    record_type: str,
    path_types: dict[str, str],
    implied_dirs: set[str],
) -> None:
    """Reject ``path`` before anything is written for it.

    A path may not sit under an archived symlink or file, and a non-directory
    may not take the place of a directory that earlier entries live in.
    """
    parts = safe_relative_parts(path)
    for index in range(1, len(parts)):
        ancestor = "/".join(parts[:index])
        ancestor_type = path_types.get(ancestor)
        if ancestor_type == "symlink":
            raise ValueError(f"{path}: path is nested under archived symlink {ancestor}")
        if ancestor_type == "file":
            raise ValueError(f"{path}: path is nested under archived file {ancestor}")
    if record_type != "dir" and path in implied_dirs:
        raise ValueError(f"{path}: archived {record_type} replaces a parent directory")


def record_implied_dirs(path: str, implied_dirs: set[str]) -> None:
    parts = safe_relative_parts(path)
    for index in range(1, len(parts)):
        implied_dirs.add("/".join(parts[:index]))


def validate_end_record(
    record: dict[str, Any],
    entries: int,
    files: int,
    dirs: int,
    symlinks: int,
    chunks: int,
    bytes_count: int,
) -> None:
    expected_entries = record.get("entries")
    expected_files = record.get("files")
    if not isinstance(expected_entries, int):
        raise ValueError("end record has invalid entries count")
    if not isinstance(expected_files, int):
        raise ValueError("end record has invalid files count")
    if expected_entries != entries:
        raise ValueError(f"entry count mismatch: expected {expected_entries}, got {entries}")
    if expected_files != files:
        raise ValueError(f"file count mismatch: expected {expected_files}, got {files}")

    optional_counts = {
        "dirs": dirs,
        "symlinks": symlinks,
        "chunks": chunks,
        "bytes": bytes_count,
    }
    for key, actual in optional_counts.items():
        expected = record.get(key)
        if expected is not None and expected != actual:
            raise ValueError(f"{key} count mismatch: expected {expected}, got {actual}")


def _process_archive(
    archive_path: Path,
    *,
    write_root: Path | None = None,
    no_symlinks: bool = False,
    collect_records: bool = False,
    preserve_special_bits: bool = False,
) -> ArchiveManifest:
    records_iter = read_json_lines(archive_path)
    try:
        first_line, header = next(records_iter)
    except StopIteration as exc:
        raise ValueError("archive is empty") from exc

    version = validate_header(first_line, header)

    records: list[ArchiveRecord] = []
    seen_paths: set[str] = set()
    path_types: dict[str, str] = {}
    implied_dirs: set[str] = set()
    entries = 0
    files = 0
    dirs = 0
    symlinks = 0
    chunks = 0
    bytes_count = 0
    saw_end = False
    active_file: ActiveFile | None = None
    dir_modes: list[tuple[Path, int]] = []

    try:
        for line_number, record in records_iter:
            if saw_end:
                raise ValueError(f"line {line_number}: archive has data after end record")

            record_type = record.get("type")
            try:
                if record_type in {"dir", "file", "symlink"}:
                    if active_file is not None:
                        raise ValueError(f"{active_file.path}: incomplete chunk stream")
                    path = record_path(record)
                    if path in seen_paths:
                        raise ValueError(f"{path}: duplicate archive path")
                    check_path_ancestry(path, str(record_type), path_types, implied_dirs)
                    seen_paths.add(path)
                    path_types[path] = str(record_type)
                    record_implied_dirs(path, implied_dirs)

                    if record_type == "dir":
                        process_dir_record(record, write_root, dir_modes, preserve_special_bits)
                        dirs += 1
                    elif record_type == "file":
                        encoding = record.get("encoding")
                        if version == 1 or encoding in {"base64", "utf8"}:
                            bytes_count += process_inline_file(
                                record, write_root, preserve_special_bits
                            )
                        elif encoding == "base64-chunks":
                            active_file = start_active_file(
                                record, write_root, preserve_special_bits
                            )
                            bytes_count += int(record["size"])
                        else:
                            raise ValueError(f"{path}: unsupported file encoding {encoding!r}")
                        files += 1
                    else:
                        process_symlink_record(record, write_root, no_symlinks)
                        symlinks += 1

                    if collect_records:
                        records.append((line_number, logical_record(record)))
                    entries += 1
                elif record_type == "chunk":
                    if version != 2:
                        raise ValueError("chunk records require archive version 2")
                    active_file = process_chunk_record(record, active_file)
                    chunks += 1
                elif record_type == "end":
                    if active_file is not None:
                        raise ValueError(f"{active_file.path}: incomplete chunk stream")
                    validate_end_record(record, entries, files, dirs, symlinks, chunks, bytes_count)
                    saw_end = True
                else:
                    raise ValueError(f"unknown record type {record_type!r}")
            except KeyError as exc:
                raise ValueError(f"line {line_number}: missing required key {exc}") from exc
            except (ValueError, TypeError) as exc:
                raise ValueError(f"line {line_number}: {exc}") from exc
            except OSError as exc:
                raise OSError(f"line {line_number}: {exc}") from exc

        if not saw_end:
            raise ValueError("archive is missing end record")
    finally:
        if active_file is not None and active_file.handle is not None:
            active_file.handle.close()

    if write_root is not None:
        for dir_path, mode in sorted(dir_modes, key=lambda item: len(item[0].parts), reverse=True):
            os.chmod(dir_path, mode)

    return ArchiveManifest(
        header=header,
        version=version,
        records=records,
        entries=entries,
        files=files,
        dirs=dirs,
        symlinks=symlinks,
        chunks=chunks,
        bytes=bytes_count,
    )


def _load_and_validate_archive(archive_path: Path) -> ArchiveManifest:
    return _process_archive(archive_path, collect_records=True)


def ensure_output_replaceable(output_dir: Path, overwrite: bool) -> None:
    if not path_exists(output_dir):
        return
    if output_dir.is_dir() and not output_dir.is_symlink():
        is_non_empty = any(output_dir.iterdir())
        if is_non_empty and not overwrite:
            raise FileExistsError(f"output directory is not empty; use --overwrite: {output_dir}")
        return
    if not overwrite:
        raise FileExistsError(f"output path exists; use --overwrite: {output_dir}")


def unique_temp_path(parent: Path, prefix: str) -> Path:
    temp_path = Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
    temp_path.rmdir()
    return temp_path


def replace_output_with_staging(staging_dir: Path, output_dir: Path, overwrite: bool) -> None:
    ensure_output_replaceable(output_dir, overwrite)

    backup_dir: Path | None = None
    if path_exists(output_dir):
        backup_dir = unique_temp_path(output_dir.parent, f".{output_dir.name}.backup-")
        output_dir.rename(backup_dir)

    try:
        staging_dir.rename(output_dir)
    except BaseException:
        if backup_dir is not None and path_exists(backup_dir) and not path_exists(output_dir):
            backup_dir.rename(output_dir)
        raise
    else:
        if backup_dir is not None and path_exists(backup_dir):
            # The restore itself has succeeded; failing to delete the old copy
            # (e.g. a read-only directory in it) must not report it as failed.
            try:
                if backup_dir.is_dir() and not backup_dir.is_symlink():
                    shutil.rmtree(backup_dir)
                else:
                    backup_dir.unlink()
            except OSError as exc:
                print(
                    f"warning: could not delete the previous {output_dir.name}, "
                    f"left at {backup_dir}: {exc}",
                    file=sys.stderr,
                )


def is_or_contains(directory: Path, path: Path) -> bool:
    """True if ``directory`` is ``path`` or one of its ancestors.

    Compared by file identity, not by name: on a case-insensitive file system
    ``/USERS/ME`` is ``/Users/me`` although the names differ.
    """
    for candidate in (path, *path.parents):
        try:
            if os.path.samefile(directory, candidate):
                return True
        except OSError:
            continue
    return False


def refuse_dangerous_overwrite(output_dir: Path, archive_path: Path) -> None:
    """Refuse to replace a directory whose deletion would be a disaster.

    ``--overwrite`` deletes the existing output directory, so it must not be
    the home directory (or above it), the working directory (or above it), or
    a directory holding the archive being restored. A symlink is exempt: only
    the link is replaced, never what it points to.
    """
    if not path_exists(output_dir) or output_dir.is_symlink():
        return
    reasons = []
    try:
        reasons.append((Path.home().resolve(), "it is your home directory or contains it"))
    except RuntimeError:  # no home directory can be determined
        pass
    reasons.append((Path.cwd().resolve(), "it is the current directory or contains it"))
    reasons.append((archive_path.resolve(), "it contains the archive being restored"))
    for protected, reason in reasons:
        if is_or_contains(output_dir, protected):
            raise ValueError(f"refusing to overwrite {output_dir}: {reason}")


@warn_positional(2)
def restore_archive(
    archive_path: Path,
    output_dir: Path,
    overwrite: bool = False,
    verify_only: bool = False,
    no_symlinks: bool = False,
    preserve_special_bits: bool = False,
) -> tuple[int, int]:
    if verify_only:
        manifest = _process_archive(archive_path)
        return manifest.entries, manifest.files

    output_dir = absolute_path(output_dir)
    if output_dir.parent == output_dir:
        raise ValueError(f"refusing to restore directly to filesystem root: {output_dir}")

    if overwrite:
        refuse_dangerous_overwrite(output_dir, archive_path)
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    ensure_output_replaceable(output_dir, overwrite)

    staging_path = Path(
        tempfile.mkdtemp(prefix=f".{output_dir.name}.restore-", dir=output_dir.parent)
    )
    staging_dir: Path | None = staging_path
    try:
        manifest = _process_archive(
            archive_path,
            write_root=staging_path,
            no_symlinks=no_symlinks,
            preserve_special_bits=preserve_special_bits,
        )
        replace_output_with_staging(staging_path, output_dir, overwrite)
        staging_dir = None
    finally:
        if staging_dir is not None and path_exists(staging_dir):
            shutil.rmtree(staging_dir, ignore_errors=True)

    return manifest.entries, manifest.files


def _main() -> int:
    args = parse_args()
    archive_path = Path(args.archive).expanduser().resolve()
    output_dir = absolute_path(Path(args.output_dir))

    try:
        entries, files = restore_archive(
            archive_path=archive_path,
            output_dir=output_dir,
            overwrite=args.overwrite,
            verify_only=args.verify_only,
            no_symlinks=args.no_symlinks,
            preserve_special_bits=args.preserve_special_bits,
        )
    except (OSError, ValueError, FileExistsError) as exc:
        print_error(exc)
        return 1

    action = "verified" if args.verify_only else "restored"
    print(f"{action} {entries} entries ({files} files)")
    return 0


def main() -> int:
    return run_main(_main)


if __name__ == "__main__":
    raise SystemExit(main())
