"""The stable public surface of the flat_packager package."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import flat_packager

STABLE_NAMES = {
    "ArchiveManifest",
    "__version__",
    "build_archive",
    "inspect_data",
    "restore_archive",
}
DEPRECATED_INTERNAL_NAMES = ("prepare_source", "process_archive", "load_and_validate_archive")


class PublicApiTests(unittest.TestCase):
    def test_all_is_the_stable_surface(self) -> None:
        self.assertEqual(set(flat_packager.__all__), STABLE_NAMES)
        for name in flat_packager.__all__:
            self.assertTrue(hasattr(flat_packager, name), msg=name)

    def test_old_internal_names_warn(self) -> None:
        for name in DEPRECATED_INTERNAL_NAMES:
            with self.subTest(name=name):
                with self.assertWarnsRegex(
                    DeprecationWarning, rf"flat_packager\.{name} is internal"
                ):
                    function = getattr(flat_packager, name)
                self.assertTrue(callable(function))

    def test_unknown_attribute_raises(self) -> None:
        with self.assertRaises(AttributeError):
            flat_packager.does_not_exist  # noqa: B018

    def test_inspect_data_loads_archive_when_no_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            source.mkdir()
            (source / "a.txt").write_text("hello\n", encoding="utf-8")
            archive = Path(tmp) / "out.flat.txt"
            flat_packager.build_archive(
                root=source,
                output_path=archive,
                source_label="source",
                tracked_only=False,
                include_git=False,
                exclude_patterns=[],
                max_file_bytes=None,
                text_encoding="auto",
                respect_gitignore=False,
            )
            data = flat_packager.inspect_data(archive)
        self.assertEqual(data["files"], 1)
        self.assertEqual(data["version"], 2)


if __name__ == "__main__":
    unittest.main()
