"""Choose the directories, files and symlinks to pack.

Shared by the JSONL archive (pack.py) and the Markdown export (markdown.py):
walking the source or listing git-tracked files, applying .gitignore,
--exclude, --include and --subdir, and the default Markdown excludes.
"""

from __future__ import annotations

import itertools
import os
import stat
import subprocess
import sys
import unicodedata
from collections.abc import Iterable, Iterator, Sequence
from operator import attrgetter, itemgetter
from pathlib import Path
from typing import NoReturn

from ._output import is_staging_dir
from ._read import changed_while_packing
from ._terminal import warn
from .patterns import matches_any, validate_patterns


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
    subdir: str | None,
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
        # Leave out paths outside the subdir first, so the default excludes
        # do not record them as skipped.
        if subdir is not None and not is_under(rel, subdir):
            continue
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
        # Validate UTF-8 only on emission so an unselected name cannot fail the pack.
        # record_skipped goes last: it records what the default excludes skip.
        return (
            (not include_git and is_git_metadata_name(name))
            or is_excluded(rel, exclude_patterns)
            or bool(ignored and ignore_key(rel) in ignored)
            or record_skipped(rel, default_excludes, skipped, is_dir=is_dir)
        )

    name_of = attrgetter("name")
    # Same order as os.walk(topdown=True) with sorted names: depth first.
    start_str = os.fspath(start or root)
    # A subdir joined to Path(".") loses the "./" prefix. Carry the archive
    # path with each directory so filtering never depends on that spelling.
    start_rel = start.relative_to(root).as_posix() if start is not None else ""
    stack = [(start_str, start_rel)]
    while stack:
        current, rel_current = stack.pop()
        # A directory replaced by a symlink after its parent was listed must
        # not be followed out of the tree.
        if current != start_str and os.path.islink(current):
            raise changed_while_packing(rel_current)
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
            kept_dirs.append((entry.path, rel))
        stack.extend(reversed(kept_dirs))

        if rel_current:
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
    # Git lists index paths even when a parent in the working tree has
    # become a symlink. Following it could read files outside the source.
    for rel, path, _kind in ordered:
        if stat.S_ISLNK(os.lstat(path).st_mode):
            raise ValueError(f"cannot pack tracked files under a symlink: {rel}")
    return ordered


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
    matched nothing" and (for ``tracked_only``) the file list and its repeated
    paths are raised or computed by the call itself, so callers can call it
    before they open, and truncate, the output.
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

    if tracked_only:
        files = sorted(
            (
                entry
                for entry in tracked_paths(
                    root,
                    exclude_patterns=exclude_patterns,
                    output_path=output_path,
                    subdir=subdir,
                    default_excludes=default_excludes,
                    skipped=skipped,
                )
                if not include_patterns or matches_any(entry[0], include_patterns)
            ),
            key=itemgetter(0),
        )
        if not files and (include_patterns or subdir is not None):
            raise ValueError(no_match_message(include_patterns, subdir, tracked=True))
        selected = [*parent_dirs_for_tracked_files(root, files), *files]
        # Git lists an unmerged path once per index stage. In a file/directory
        # conflict, a listed path can also be the parent of another.
        by_path = sorted(selected, key=itemgetter(0))
        for (rel, _, _), (following, _, _) in itertools.pairwise(by_path):
            if rel == following:
                raise ValueError(
                    f"a selected path appears more than once: {rel} (if it has a merge "
                    "conflict, resolve it and run 'git add', or leave it out with --exclude)"
                )
        return iter(selected)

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
