"""Heuristics for file names that commonly hold credentials."""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import PurePosixPath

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


def looks_like_secret(rel_path: str) -> bool:
    name = PurePosixPath(rel_path).name
    lowered = name.lower()
    if lowered.endswith(SAFE_SUFFIXES):
        return False
    return any(fnmatchcase(lowered, pattern) for pattern in SECRET_NAME_PATTERNS)
