from __future__ import annotations

import io
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from flat_packager.archive import read_json_lines
from flat_packager.pack import build_archive
from flat_packager.text_encoding import path_looks_like_text, should_store_as_utf8
from flat_packager.unpack import restore_archive


class PathLooksLikeTextTests(unittest.TestCase):
    def test_text_dotfiles_are_detected(self) -> None:
        # Regression for #26: PurePosixPath(".gitignore").suffix is "", so
        # dotfiles listed as extensions never matched.
        for path in (
            ".gitignore",
            ".gitattributes",
            ".gitmodules",
            ".env",
            ".editorconfig",
            ".dockerignore",
            "src/.gitignore",
            "deep/nested/.prettierrc",
        ):
            with self.subTest(path=path):
                self.assertTrue(path_looks_like_text(path))

    def test_env_variants_are_detected(self) -> None:
        for path in (".env.example", ".env.local", "app/.env.production", ".ENV.Local"):
            with self.subTest(path=path):
                self.assertTrue(path_looks_like_text(path))

    def test_existing_rules_still_apply(self) -> None:
        for path in ("a.py", "prod.env", "README.md", "Makefile", "docs/README"):
            with self.subTest(path=path):
                self.assertTrue(path_looks_like_text(path))

    def test_unknown_files_are_not_text(self) -> None:
        for path in ("image.png", "data.bin", ".DS_Store", ".hidden", "envfile", "a.envy"):
            with self.subTest(path=path):
                self.assertFalse(path_looks_like_text(path))

    def test_dotfile_with_invalid_utf8_still_uses_base64(self) -> None:
        self.assertFalse(should_store_as_utf8(".gitignore", b"\xff\xfe", "auto"))
        self.assertTrue(should_store_as_utf8(".gitignore", b"*.pyc\n", "auto"))


class DotfileArchiveTests(unittest.TestCase):
    def setUp(self) -> None:
        self.work_dir = Path(tempfile.mkdtemp(prefix="flat-packager-text-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.work_dir, ignore_errors=True)

    def test_dotfiles_are_stored_as_readable_utf8_and_round_trip(self) -> None:
        repo = self.work_dir / "repo"
        repo.mkdir()
        files = {
            ".gitignore": b"*.pyc\nnode_modules/\n",
            ".gitattributes": b"* text=auto\n",
            ".env.example": b"API_URL=https://example.invalid\n",
            ".editorconfig": b"root = true\n",
        }
        for name, content in files.items():
            (repo / name).write_bytes(content)

        archive = self.work_dir / "repo.flat.txt"
        with redirect_stderr(io.StringIO()):
            build_archive(
                root=repo,
                output_path=archive,
                source_label="repo",
                tracked_only=False,
                include_git=False,
                exclude_patterns=[],
                max_file_bytes=None,
                text_encoding="auto",
                respect_gitignore=False,
            )

        encodings = {
            record["path"]: record.get("encoding")
            for _line, record in read_json_lines(archive)
            if record.get("type") == "file"
        }
        self.assertEqual(encodings, {name: "utf8" for name in files})

        output = self.work_dir / "out"
        restore_archive(
            archive_path=archive,
            output_dir=output,
            overwrite=False,
            verify_only=False,
            no_symlinks=False,
        )
        for name, content in files.items():
            self.assertEqual((output / name).read_bytes(), content)


if __name__ == "__main__":
    unittest.main()
