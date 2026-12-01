"""Windows-specific restore safety tests.

Windows path rules differ from POSIX: a component such as ``D:x`` is a
drive-relative path that replaces everything joined before it, ``name:stream``
addresses an NTFS alternate data stream, device names such as ``CON`` and
``NUL`` are reserved, and trailing dots and spaces are stripped. These tests
check that a restore never writes outside the output directory and rejects
such names. They only run on Windows.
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


def write_single_file_archive(archive: Path, rel_path: str, content: bytes) -> None:
    with archive.open("w", encoding="utf-8", newline="\n") as handle:
        emit_json_line(handle, {"type": ARCHIVE_KIND, "version": 1})
        emit_json_line(
            handle,
            {
                "type": "file",
                "path": rel_path,
                "mode": 0o644,
                "size": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
                "encoding": "base64",
                "content": base64.b64encode(content).decode("ascii"),
            },
        )
        emit_json_line(handle, {"type": "end", "entries": 1, "files": 1})


@unittest.skipUnless(os.name == "nt", "Windows path semantics")
class WindowsRestorePathTests(unittest.TestCase):
    def setUp(self) -> None:
        self.work_dir = Path(tempfile.mkdtemp(prefix="flat-packager-win-"))
        self.original_cwd = Path.cwd()

    def tearDown(self) -> None:
        os.chdir(self.original_cwd)
        shutil.rmtree(self.work_dir, ignore_errors=True)

    def restore(self, archive: Path, output: Path) -> Exception | None:
        try:
            restore_archive(
                archive_path=archive,
                output_dir=output,
                overwrite=False,
                verify_only=False,
                no_symlinks=False,
            )
        except (ValueError, OSError) as exc:
            return exc
        return None

    def assert_drive_relative_path_does_not_escape(self, template: str) -> None:
        # A drive-relative path ("D:x") only escapes when it names a different
        # drive than the output directory, so put the "outside" directory and
        # the current directory on the checkout's drive and restore to TEMP.
        outside = Path(tempfile.mkdtemp(prefix="flat-packager-outside-", dir=self.original_cwd))
        self.addCleanup(shutil.rmtree, outside, True)
        if outside.drive.lower() == self.work_dir.drive.lower():
            self.skipTest(f"needs two drives; TEMP and checkout are both on {outside.drive}")
        os.chdir(outside)

        rel_path = template.format(drive=outside.drive)
        archive = self.work_dir / "archive.flat.txt"
        output = self.work_dir / "output"
        write_single_file_archive(archive, rel_path, b"escaped\n")

        error = self.restore(archive, output)

        escaped = sorted(p.name for p in outside.iterdir())
        self.assertEqual(
            escaped,
            [],
            f"archive path {rel_path!r} wrote {escaped} into {outside} "
            f"(outside the output directory {output}); restore error: {error!r}",
        )
        self.assertIsInstance(error, ValueError, f"{rel_path!r} was not rejected")
        self.assertFalse(output.exists())

    def test_drive_relative_path_does_not_escape(self) -> None:
        self.assert_drive_relative_path_does_not_escape("{drive}escaped.txt")

    def test_nested_drive_relative_path_does_not_escape(self) -> None:
        self.assert_drive_relative_path_does_not_escape("sub/{drive}escaped.txt")

    def assert_rejected(self, rel_path: str) -> None:
        archive = self.work_dir / "archive.flat.txt"
        output = self.work_dir / "output"
        write_single_file_archive(archive, rel_path, b"data\n")
        error = self.restore(archive, output)
        self.assertIsInstance(
            error, ValueError, f"{rel_path!r} was accepted on Windows (error: {error!r})"
        )
        self.assertFalse(output.exists())

    def test_alternate_data_stream_is_rejected(self) -> None:
        self.assert_rejected("file.txt:hidden")

    def test_reserved_device_names_are_rejected(self) -> None:
        for rel_path in ("NUL", "nul.txt", "aux.py", "COM1/x.txt", "sub/LPT1", "CONIN$"):
            with self.subTest(path=rel_path):
                self.assert_rejected(rel_path)

    def test_trailing_dot_or_space_is_rejected(self) -> None:
        for rel_path in ("name.", "name ", "dir./x.txt", "dir /x.txt"):
            with self.subTest(path=rel_path):
                self.assert_rejected(rel_path)

    def test_ordinary_names_still_restore(self) -> None:
        archive = self.work_dir / "archive.flat.txt"
        output = self.work_dir / "output"
        write_single_file_archive(archive, "src/console.py", b"print(1)\n")
        self.assertIsNone(self.restore(archive, output))
        self.assertEqual((output / "src" / "console.py").read_bytes(), b"print(1)\n")


if __name__ == "__main__":
    unittest.main()
