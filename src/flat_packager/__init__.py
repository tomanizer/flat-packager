"""Pack and restore repositories through a single flat text archive."""

from __future__ import annotations

from flat_packager.inspect import inspect_data
from flat_packager.pack import build_archive, prepare_source
from flat_packager.unpack import (
    ArchiveManifest,
    load_and_validate_archive,
    process_archive,
    restore_archive,
)

__version__ = "0.5.2"

__all__ = [
    "ArchiveManifest",
    "__version__",
    "build_archive",
    "inspect_data",
    "load_and_validate_archive",
    "prepare_source",
    "process_archive",
    "restore_archive",
]
