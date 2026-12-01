"""The canonical source tree that the golden archive fixtures were packed from.

Fixtures in ``tests/fixtures/archives`` are made by released versions of
flat-packager from exactly this tree (see ``scripts/make_golden_archives.sh``).
Never change the tree: existing fixtures would no longer match it.
"""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

FILES: dict[str, bytes] = {
    "README.md": b"# Golden fixture\n\nPlain ASCII text.\n",
    "src/app.py": "größe = 1\n".encode(),
    "data/blob.bin": bytes(range(256)) * 11 + bytes(184),
    "empty.txt": b"",
    ".gitignore": b"*.log\n",
    "docs/naïve-ünïcode.md": "# Ünïcode name\n".encode(),
}
EXECUTABLE = {"src/app.py"}
EMPTY_DIRS = ["empty_dir"]
SYMLINKS = {"link-to-readme": "README.md"}

Description = dict[str, tuple[object, ...]]


def build_tree(dest: Path) -> None:
    """Create the canonical tree under ``dest`` (which must not exist yet)."""
    dest.mkdir(parents=True)
    for rel, content in FILES.items():
        path = dest / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        path.chmod(0o755 if rel in EXECUTABLE else 0o644)
    for rel in EMPTY_DIRS:
        (dest / rel).mkdir()
    for rel, target in SYMLINKS.items():
        os.symlink(target, dest / rel)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def expected(*, symlinks_as_files: bool, check_exec: bool) -> Description:
    """What ``describe()`` returns for a faithful restore of the canonical tree."""
    result: Description = {}
    for rel, content in FILES.items():
        parts = rel.split("/")
        for depth in range(1, len(parts)):
            result["/".join(parts[:depth])] = ("dir",)
        result[rel] = ("file", _sha256(content), check_exec and rel in EXECUTABLE)
    for rel in EMPTY_DIRS:
        result[rel] = ("dir",)
    for rel, target in SYMLINKS.items():
        if symlinks_as_files:
            result[rel] = ("file", _sha256((target + "\n").encode()), False)
        else:
            result[rel] = ("symlink", target)
    return result


def describe(root: Path, *, check_exec: bool) -> Description:
    """Describe every entry under ``root`` by repo-relative POSIX path."""
    result: Description = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            path = Path(dirpath) / name
            rel = path.relative_to(root).as_posix()
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                result[rel] = ("symlink", os.readlink(path))
            elif stat.S_ISDIR(info.st_mode):
                result[rel] = ("dir",)
            else:
                executable = check_exec and bool(info.st_mode & 0o111)
                result[rel] = ("file", _sha256(path.read_bytes()), executable)
    return result
