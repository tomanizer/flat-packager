"""Property test: no archive, however malformed, writes outside the output dir.

Hypothesis generates record sequences built from a small, adversarial
vocabulary (symlinks to an outside directory, nested paths under them, case
variants, '..', absolute paths, chunk streams) and restores each one. Whether
the restore succeeds or fails, nothing may appear outside the output directory.
This would have caught the 0.4.0/0.4.1 symlink path traversal.
"""

from __future__ import annotations

import base64
import hashlib
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from flat_packager.archive import ARCHIVE_KIND, emit_json_line
from flat_packager.unpack import restore_archive

try:
    from hypothesis import HealthCheck, example, given, settings
    from hypothesis import strategies as st
except ImportError:  # pragma: no cover - exercised when hypothesis is absent
    if os.environ.get("CI"):
        raise  # CI must run this test, not skip it
    st = None

OUTSIDE = "__OUTSIDE__"  # replaced with the absolute path of the outside dir

if st is not None:
    settings.register_profile(
        "default",
        max_examples=500,
        deadline=None,
        database=None,
        suppress_health_check=[HealthCheck.too_slow],
    )
    settings.register_profile(
        "ci",
        max_examples=1000,
        deadline=None,
        database=None,
        derandomize=True,
        suppress_health_check=[HealthCheck.too_slow],
    )
    settings.load_profile("ci" if os.environ.get("CI") else "default")

    # Mostly valid paths, so generated archives get past the first record and
    # reach the interesting combinations (symlink, then a path through it).
    components = st.sampled_from(["a", "b", "link", "link", "Link", "LINK", "x"])
    valid_paths = st.lists(components, min_size=1, max_size=3).map("/".join)
    invalid_paths = st.sampled_from(
        ["..", "../x", "link/../..", "./a", "a//b", "", ".", OUTSIDE + "/a", "a\\b"]
    )
    paths = st.one_of(valid_paths, valid_paths, valid_paths, valid_paths, invalid_paths)
    targets = st.sampled_from(
        [
            OUTSIDE,
            OUTSIDE,
            OUTSIDE + "/a",
            "../outside",
            "../outside",
            "../../outside",
            "..",
            ".",
            "a",
            "/",
            "link",
        ]
    )
    contents = st.binary(max_size=8)

    @st.composite
    def records(draw):
        kind = draw(st.sampled_from(["dir", "file", "file", "symlink", "chunked"]))
        path = draw(paths)
        if kind == "dir":
            return [{"type": "dir", "path": path, "mode": draw(st.sampled_from([0o755, 0o700]))}]
        if kind == "symlink":
            return [{"type": "symlink", "path": path, "mode": 0o777, "target": draw(targets)}]
        data = draw(contents)
        if kind == "file":
            return [
                {
                    "type": "file",
                    "path": path,
                    "mode": 0o644,
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "encoding": draw(st.sampled_from(["base64", "utf8"]))
                    if data.isascii()
                    else "base64",
                    "content": data.decode("ascii")
                    if data.isascii() and draw(st.booleans())
                    else base64.b64encode(data).decode("ascii"),
                }
            ]
        chunk_path = draw(st.one_of(st.just(path), paths))
        pieces = [data[: len(data) // 2], data[len(data) // 2 :]] if data else []
        out = [
            {
                "type": "file",
                "path": path,
                "mode": 0o644,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "encoding": "base64-chunks",
                "chunks": len(pieces),
            }
        ]
        for index, piece in enumerate(pieces):
            out.append(
                {
                    "type": "chunk",
                    "path": chunk_path,
                    "index": index,
                    "size": len(piece),
                    "sha256": hashlib.sha256(piece).hexdigest(),
                    "content": base64.b64encode(piece).decode("ascii"),
                }
            )
        return out

    archives = st.lists(records(), min_size=1, max_size=6).map(
        lambda groups: [record for group in groups for record in group]
    )


def substitute(value, outside: str):
    if isinstance(value, str):
        return value.replace(OUTSIDE, outside)
    if isinstance(value, dict):
        return {key: substitute(item, outside) for key, item in value.items()}
    return value


def snapshot(directory: Path) -> set[str]:
    return {
        os.path.relpath(os.path.join(current, name), directory)
        for current, dirs, files in os.walk(directory)
        for name in dirs + files
    }


@unittest.skipIf(st is None, "hypothesis is not installed")
class RestoreFuzzTests(unittest.TestCase):
    if st is not None:

        @given(archives, st.booleans())
        # The 0.4.0/0.4.1 escape: a symlink to an outside dir, then a path through it.
        @example(
            [
                {"type": "symlink", "path": "link", "mode": 0o777, "target": OUTSIDE},
                {"type": "dir", "path": "link/x", "mode": 0o755},
            ],
            False,
        )
        @example(
            [
                {"type": "symlink", "path": "Link", "mode": 0o777, "target": OUTSIDE},
                {
                    "type": "file",
                    "path": "link/owned",
                    "mode": 0o644,
                    "size": 0,
                    "sha256": hashlib.sha256(b"").hexdigest(),
                    "encoding": "base64",
                    "content": "",
                },
            ],
            False,
        )
        def test_restore_never_writes_outside_output(self, record_list, no_symlinks) -> None:
            work = Path(tempfile.mkdtemp(prefix="flat-packager-fuzz-"))
            try:
                outside = work / "outside"
                outside.mkdir()
                (outside / "a").mkdir()
                parent = work / "parent"
                parent.mkdir()
                before_outside = snapshot(outside)
                archive = work / "archive.flat.txt"
                with archive.open("w", encoding="utf-8", newline="\n") as handle:
                    emit_json_line(handle, {"type": ARCHIVE_KIND, "version": 2})
                    entries = files = 0
                    for record in record_list:
                        emit_json_line(handle, substitute(record, str(outside)))
                        if record["type"] in {"dir", "file", "symlink"}:
                            entries += 1
                            files += record["type"] == "file"
                    emit_json_line(handle, {"type": "end", "entries": entries, "files": files})

                output = parent / "output"
                try:
                    restore_archive(
                        archive_path=archive,
                        output_dir=output,
                        overwrite=False,
                        verify_only=False,
                        no_symlinks=no_symlinks,
                    )
                except (ValueError, OSError):
                    restored = False
                else:
                    restored = True

                self.assertEqual(snapshot(outside), before_outside, "write escaped to outside dir")
                leftovers = set(os.listdir(parent))
                self.assertEqual(leftovers, {"output"} if restored else set(), leftovers)
                self.assertEqual(set(os.listdir(work)), {"outside", "parent", "archive.flat.txt"})
            finally:
                shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
