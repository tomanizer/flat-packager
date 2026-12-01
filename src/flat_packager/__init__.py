"""Pack and restore repositories through a single flat text archive.

The public API is the names in ``__all__``. Submodules are internal.
"""

from __future__ import annotations

import warnings
from typing import Any

from flat_packager.inspect import inspect_data
from flat_packager.pack import build_archive
from flat_packager.unpack import ArchiveManifest, restore_archive

__version__ = "0.5.2"

__all__ = [
    "ArchiveManifest",
    "__version__",
    "build_archive",
    "inspect_data",
    "restore_archive",
]

# Removed from the public API in 0.6; the shims below go away in 1.0.
_DEPRECATED_INTERNAL = {
    "prepare_source": ("flat_packager.pack", "_prepare_source"),
    "process_archive": ("flat_packager.unpack", "_process_archive"),
    "load_and_validate_archive": ("flat_packager.unpack", "_load_and_validate_archive"),
}


def __getattr__(name: str) -> Any:
    if name in _DEPRECATED_INTERNAL:
        module_name, attribute = _DEPRECATED_INTERNAL[name]
        warnings.warn(
            f"flat_packager.{name} is internal and will be removed in 1.0",
            DeprecationWarning,
            stacklevel=2,
        )
        module = __import__(module_name, fromlist=[attribute])
        return getattr(module, attribute)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
