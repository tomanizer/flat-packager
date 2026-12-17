"""Every archive written by an earlier release must still restore exactly."""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import golden_tree

from flat_packager import restore_archive

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "archives"
LARGE_TEXT_FIXTURE = "0.5.2/v2-large-text.flat.txt.gz"
EXPECTED_FIXTURES = {
    "0.4.2/v1-base64.flat.txt",
    "0.4.2/v2-base64.flat.txt",
    "0.4.2/v2-base64.flat.txt.gz",
    "0.5.2/v1-utf8.flat.txt",
    "0.5.2/v2-auto.flat.txt",
    "0.5.2/v2-auto.flat.txt.gz",
    LARGE_TEXT_FIXTURE,
}
# Windows runners can't reliably create symlinks or keep exec bits.
ON_WINDOWS = os.name == "nt"


def fixture_paths(root: Path = FIXTURES) -> list[str]:
    """Fixture archives under ``root``, ignoring dotfiles such as Finder's .DS_Store."""
    return sorted(
        path.relative_to(root).as_posix()
        for path in root.glob("*/*")
        if path.is_file() and not path.name.startswith(".")
    )


class GoldenArchiveTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="flat-packager-golden-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_fixture_paths_ignore_dotfiles(self) -> None:
        (self.tmp / "9.9.9").mkdir()
        (self.tmp / "9.9.9" / "v2.flat.txt").write_text("{}\n", encoding="utf-8")
        (self.tmp / "9.9.9" / ".DS_Store").write_bytes(b"\0")
        self.assertEqual(fixture_paths(self.tmp), ["9.9.9/v2.flat.txt"])

    def test_fixture_matrix_is_complete(self) -> None:
        self.assertEqual(set(fixture_paths()), EXPECTED_FIXTURES)

    def test_fixture_bytes_match_sha256sums(self) -> None:
        recorded = {}
        for line in (FIXTURES / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
            digest, name = line.split(maxsplit=1)
            recorded[name] = digest
        self.assertEqual(set(recorded), set(fixture_paths()))
        for name, digest in recorded.items():
            with self.subTest(fixture=name):
                actual = hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest()
                self.assertEqual(actual, digest)

    def test_canonical_fixtures_restore_to_canonical_tree(self) -> None:
        expected = golden_tree.expected(symlinks_as_files=ON_WINDOWS, check_exec=not ON_WINDOWS)
        for name in sorted(EXPECTED_FIXTURES - {LARGE_TEXT_FIXTURE}):
            with self.subTest(fixture=name):
                output = self.tmp / name.replace("/", "_")
                restore_archive(
                    archive_path=FIXTURES / name,
                    output_dir=output,
                    overwrite=False,
                    verify_only=False,
                    no_symlinks=ON_WINDOWS,
                )
                actual = golden_tree.describe(output, check_exec=not ON_WINDOWS)
                self.assertEqual(actual, expected)

    def test_restore_text_above_default_inline_limit(self) -> None:
        output = self.tmp / "restored"
        restore_archive(
            archive_path=FIXTURES / LARGE_TEXT_FIXTURE,
            output_dir=output,
            overwrite=False,
            verify_only=False,
            no_symlinks=False,
        )
        # Four distinct 1 MiB chunks plus a one-byte tail in the 0.5.2 archive.
        expected = b"".join(letter * (1024 * 1024) for letter in (b"A", b"B", b"C", b"D")) + b"\n"
        path = output / "large.txt"
        self.assertEqual(list(output.iterdir()), [path])
        self.assertFalse(path.is_symlink())
        self.assertEqual(path.read_bytes(), expected)

    def test_every_fixture_verifies(self) -> None:
        for name in fixture_paths():
            with self.subTest(fixture=name):
                restore_archive(
                    archive_path=FIXTURES / name,
                    output_dir=self.tmp / "unused",
                    overwrite=False,
                    verify_only=True,
                    no_symlinks=False,
                )
                self.assertFalse((self.tmp / "unused").exists())


if __name__ == "__main__":
    unittest.main()
