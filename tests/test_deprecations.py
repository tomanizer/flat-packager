"""0.6 deprecations of build_archive()/restore_archive() defaults and positional options."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from flat_packager import build_archive, restore_archive
from flat_packager.archive import read_json_lines

SRC = Path(__file__).resolve().parents[1] / "src"


def file_encodings(archive: Path) -> set[str]:
    return {
        str(record["encoding"])
        for _line, record in read_json_lines(archive)
        if record.get("type") == "file"
    }


class DeprecationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="flat-packager-deprecation-")
        self.tmp = Path(self._tmp.name)
        self.source = self.tmp / "source"
        self.source.mkdir()
        (self.source / "a.txt").write_text("hello\n", encoding="utf-8")
        self.archive = self.tmp / "out.flat.txt"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def explicit_build(self, **overrides: object) -> None:
        options: dict[str, object] = {
            "root": self.source,
            "output_path": self.archive,
            "source_label": "source",
            "text_encoding": "auto",
            "respect_gitignore": False,
        }
        options.update(overrides)
        build_archive(**options)  # type: ignore[arg-type]

    def test_text_encoding_default_warns(self) -> None:
        with self.assertWarnsRegex(
            DeprecationWarning,
            r"build_archive\(\): text_encoding defaults to 'base64' but will default to "
            r"'auto' in 1\.0; pass text_encoding explicitly",
        ) as caught:
            build_archive(
                root=self.source,
                output_path=self.archive,
                source_label="source",
                respect_gitignore=False,
            )
        self.assertEqual(caught.filename, __file__)
        self.assertNotIn("utf8", file_encodings(self.archive))

    def test_respect_gitignore_default_warns(self) -> None:
        with self.assertWarnsRegex(
            DeprecationWarning,
            r"build_archive\(\): respect_gitignore defaults to False but will default to "
            r"True in 1\.0; pass respect_gitignore explicitly",
        ) as caught:
            build_archive(
                root=self.source,
                output_path=self.archive,
                source_label="source",
                text_encoding="auto",
            )
        self.assertEqual(caught.filename, __file__)

    def test_explicit_options_do_not_warn(self) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            self.explicit_build()
        self.assertEqual(file_encodings(self.archive), {"utf8"})

    def test_positional_options_warn(self) -> None:
        with self.assertWarnsRegex(
            DeprecationWarning,
            r"build_archive\(\): passing options positionally is deprecated; pass them as "
            r"keyword arguments \(required from 1\.0\)",
        ) as caught:
            build_archive(  # type: ignore[misc]
                self.source,
                self.archive,
                "source",
                False,
                text_encoding="auto",
                respect_gitignore=False,
            )
        self.assertEqual(caught.filename, __file__)

    def test_restore_positional_options_warn(self) -> None:
        self.explicit_build()
        with self.assertWarnsRegex(
            DeprecationWarning, r"restore_archive\(\): passing options positionally"
        ):
            restore_archive(self.archive, self.tmp / "out", False, False, False)  # type: ignore[misc]
        self.assertTrue((self.tmp / "out" / "a.txt").is_file())

    def test_restore_keyword_defaults(self) -> None:
        self.explicit_build()
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            restore_archive(archive_path=self.archive, output_dir=self.tmp / "out")
        self.assertEqual((self.tmp / "out" / "a.txt").read_text(encoding="utf-8"), "hello\n")

    def test_cli_pack_emits_no_deprecation_warning(self) -> None:
        result = subprocess.run(
            [
                sys.executable,
                "-W",
                "error::DeprecationWarning",
                "-m",
                "flat_packager.pack",
                str(self.source),
                str(self.archive),
            ],
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONPATH": str(SRC)},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("DeprecationWarning", result.stderr)


if __name__ == "__main__":
    unittest.main()
