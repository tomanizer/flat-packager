from __future__ import annotations

import io
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from flat_packager.pack import main


class RepeatedExportTests(unittest.TestCase):
    def pack(self, source: Path, output: Path, *options: str) -> str:
        stderr = io.StringIO()
        with (
            patch.object(sys, "argv", ["flat-pack", str(source), str(output), *options]),
            redirect_stdout(io.StringIO()),
            redirect_stderr(stderr),
        ):
            self.assertEqual(main(), 0, stderr.getvalue())
        return stderr.getvalue()

    def test_external_exports_keep_excluded_material_out_of_later_exports(self) -> None:
        marker = "SYNTHETIC_REPEATED_EXPORT_MARKER"
        public_text = "Shareable example"
        fixture_path = "fixtures/v1-utf8.flat.txt"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            (root / "fixtures").mkdir(parents=True)
            exports = root.parent / "exports"
            exports.mkdir()
            (root / ".env").write_text(marker, encoding="utf-8")
            (root / "public.txt").write_text(public_text, encoding="utf-8")
            fixture = Path(__file__).parent / "fixtures" / "archives" / "0.5.2" / "v1-utf8.flat.txt"
            shutil.copyfile(fixture, root / fixture_path)

            for suffix, options in (
                (".flat.txt", ()),
                (".md", ("--output-format", "markdown")),
            ):
                with self.subTest(suffix=suffix):
                    first = exports / f"previous{suffix}"
                    second = exports / f"repo{suffix}"

                    warning = self.pack(root, first, *options)
                    self.assertIn("likely secret file: .env", warning)
                    self.assertIn(marker, first.read_text(encoding="utf-8"))

                    stderr = self.pack(
                        root, second, *options, "--exclude", ".env", "--fail-on-secrets"
                    )
                    self.assertEqual(stderr, "")
                    shared = second.read_text(encoding="utf-8")
                    self.assertNotIn(marker, shared)
                    self.assertNotIn(first.name, shared)
                    self.assertIn("public.txt", shared)
                    self.assertIn(public_text, shared)
                    self.assertIn(fixture_path, shared)

    def test_fail_on_secrets_help_describes_filename_only_checks(self) -> None:
        with (
            patch.object(sys, "argv", ["flat-pack", "--help"]),
            redirect_stdout(io.StringIO()) as stdout,
            self.assertRaises(SystemExit) as exit_info,
        ):
            main()
        self.assertEqual(exit_info.exception.code, 0)
        help_text = " ".join(stdout.getvalue().split())
        self.assertIn("Checks filenames only.", help_text)
