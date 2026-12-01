from __future__ import annotations

import sys
import unittest
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from flat_packager import __version__


class VersionTests(unittest.TestCase):
    def test_version_matches_pyproject(self) -> None:
        pyproject = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(
            encoding="utf-8"
        )
        for line in pyproject.splitlines():
            if line.startswith("version = "):
                declared = line.split("=", 1)[1].strip().strip('"')
                self.assertEqual(__version__, declared)
                return
        self.fail("version not found in pyproject.toml")

    def test_installed_metadata_matches_module_version(self) -> None:
        try:
            installed = version("flat-packager")
        except PackageNotFoundError:
            self.skipTest("flat-packager is not installed")
        self.assertEqual(installed, __version__)


if __name__ == "__main__":
    unittest.main()
