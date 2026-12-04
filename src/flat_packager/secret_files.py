"""Heuristics for file names that commonly hold credentials."""

from __future__ import annotations

import re
from fnmatch import translate

from ._terminal import warn

SECRET_NAME_PATTERNS = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    ".npmrc",
    ".pypirc",
    ".netrc",
    ".htpasswd",
    ".git-credentials",
    "credentials*.json",
    "*.tfvars",
)

# Templates and public keys that match the patterns above but are meant to be shared.
SAFE_SUFFIXES = (".example", ".sample", ".template", ".dist", ".pub")


# fnmatchcase(name, p) is re.match(translate(p), name): one regex for all of them.
_SECRET_NAME_RE = re.compile("|".join(translate(pattern) for pattern in SECRET_NAME_PATTERNS))


def looks_like_secret(rel_path: str) -> bool:
    lowered = rel_path.rpartition("/")[2].lower()
    if lowered.endswith(SAFE_SUFFIXES):
        return False
    return _SECRET_NAME_RE.match(lowered) is not None


def check_secret(rel_path: str, fail_on_secrets: bool) -> None:
    """Warn about packing a likely secret file, or refuse with ``fail_on_secrets``."""
    if not looks_like_secret(rel_path):
        return
    if fail_on_secrets:
        raise ValueError(
            f"refusing to pack likely secret file: {rel_path} "
            "(exclude it with --exclude, or drop --fail-on-secrets)"
        )
    warn(f"packing likely secret file: {rel_path}")
