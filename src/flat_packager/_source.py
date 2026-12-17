"""Source metadata shared by the archive and Markdown writers."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit


class SourceLabel(str):
    """A CLI label already selected using the known local or remote origin."""


def scp_parts(source: str) -> tuple[str, str] | None:
    """Split [user@]host:path, allowing a domain username and bracketed IPv6."""
    authority, colon, path = source.partition(":")
    if not colon or not authority or "/" in authority:
        return None
    if authority.rpartition("@")[2].startswith("["):
        bracketed, end, suffix = source.partition("]:")
        if end:
            return bracketed + "]", suffix
    return authority, path


def _url_label(source: str) -> str | None:
    # Git can treat ? and # as SSH username characters and decode %40 as @.
    # Check the full authority before urlsplit interprets those delimiters.
    authority = source.partition("//")[2].partition("/")[0]
    user, _, host = authority.rpartition("@")
    if "?" in user or "#" in user or "%2f" in user.lower():
        return "remote"
    if "%" in host or "\\" in host or not host.isprintable():
        return "remote"
    try:
        url = urlsplit(source)
        port = url.port
    except ValueError:
        return "remote"
    if not url.scheme and not url.netloc:
        return None  # e.g. a local path starting with three slashes
    if url.scheme == "file" and not url.netloc:
        return url._replace(query="", fragment="").geturl()
    if not url.hostname or any(char.isspace() for char in url.hostname):
        return "remote"
    # Accept only the parsed hostname and optional port, including bracketed IPv6.
    netloc = url.netloc.rpartition("@")[2]
    expected = f"[{url.hostname}]" if netloc.startswith("[") else url.hostname
    if port is not None:
        expected += f":{port}"
    if netloc.lower() != expected.lower():
        return "remote"
    return url._replace(netloc=netloc, query="", fragment="").geturl()


def display_source(source: str, root: Path | None = None) -> str:
    """Keep the repository identity, never URL userinfo, query or fragment."""
    # Resolving a local path loses symlink names and can collapse leading //.
    if isinstance(source, SourceLabel):
        return source
    if root is not None and "://" not in source and Path(source).absolute() == root.absolute():
        return source
    # Strip whole queries: even an unfamiliar parameter can carry a token.
    base = source.partition("?")[0].partition("#")[0]
    if "://" in base or base.startswith("//"):
        label = _url_label(source)
        if label is not None:
            return label
    # Unlike URL userinfo, an SSH username can contain literal ? or #.
    # Find the scp host separator first, then trim only the path suffix.
    parts = scp_parts(source)
    if parts is None:
        return base if base.startswith("git@") else source
    authority, path = parts
    # A one-letter host is valid on POSIX. Preserve drive paths on Windows
    # and drive-absolute labels supplied directly to a writer. A question
    # mark cannot be part of a Windows filename.
    if len(authority) == 1 and authority.isascii() and authority.isalpha() and "?" not in source:
        if os.name == "nt" or (root is not None and path.startswith(("/", "\\"))):
            return source
    user, _, host = authority.rpartition("@")
    # A malformed host or a suffix containing another user@host: prefix
    # can make the boundary ambiguous. Avoid echoing any part of it.
    if "?" in host or "#" in host or ("@" in user and ("?" in user or "#" in user)):
        return "remote"
    path = path.partition("?")[0].partition("#")[0]
    return f"{authority if user == 'git' else host}:{path}"
