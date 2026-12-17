"""Source metadata shared by the archive and Markdown writers."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit


class LocalSource(str):
    """The original CLI spelling of a path already identified as local."""


def display_source(source: str, root: Path | None = None) -> str:
    """Keep the repository identity, never URL userinfo, query or fragment."""
    # Resolving a local path loses symlink names and can collapse leading //.
    if isinstance(source, LocalSource):
        return source
    if root is not None and "://" not in source and Path(source).absolute() == root.absolute():
        return source
    # Strip whole queries: even an unfamiliar parameter can carry a token.
    base = source.partition("?")[0].partition("#")[0]
    if "://" in base or base.startswith("//"):
        try:
            url = urlsplit(base)
        except ValueError:
            # Invalid authorities (e.g. unmatched IPv6 brackets) may contain secrets.
            return "remote"
        if url.netloc or url.scheme == "file":
            host = url.netloc.rpartition("@")[2]  # retain brackets and port
            return url._replace(netloc=host).geturl()
        if url.scheme:
            return "remote"
    if base.startswith("git@"):
        return base
    # Git accepts [user@]host:path. A single drive letter is a local path.
    authority, colon, path = base.partition(":")
    if colon and authority and "/" not in authority and "\\" not in authority:
        if len(authority) == 1 and authority.isalpha():
            return source
        return f"{authority.rpartition('@')[2]}:{path}"
    return source
