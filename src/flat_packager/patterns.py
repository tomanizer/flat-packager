"""Gitignore-style path pattern matching for --exclude (and friends).

Semantics, applied to archive-relative POSIX paths such as ``pkg/src/a.py``:

* A pattern without a ``/`` (ignoring one trailing ``/``) matches any single
  path component, so ``node_modules`` or ``*.pyc`` match at any depth.
* A pattern containing a ``/`` is anchored to the repository root. A leading
  ``/`` is allowed and only anchors.
* ``*`` and ``?`` never match ``/``; ``[...]`` is a character class (``[!...]``
  negates). ``**`` as a whole component matches zero or more components.
* A trailing ``/`` is accepted and ignored (it does not restrict the match to
  directories).
* A pattern that matches a directory also matches everything below it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache


def _translate_component(component: str) -> str:
    out: list[str] = []
    i = 0
    n = len(component)
    while i < n:
        char = component[i]
        i += 1
        if char == "*":
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        elif char == "[":
            j = i
            if j < n and component[j] in "!^":
                j += 1
            if j < n and component[j] == "]":
                j += 1
            while j < n and component[j] != "]":
                j += 1
            if j >= n:
                out.append(re.escape(char))
                continue
            body = component[i:j]
            i = j + 1
            negate = body[:1] in ("!", "^")
            if negate:
                body = body[1:]
            body = body.replace("\\", "\\\\").replace("]", "\\]").replace("[", "\\[")
            out.append(f"[^/{body}]" if negate else f"[{body}]")
        else:
            out.append(re.escape(char))
    return "".join(out)


@dataclass(frozen=True)
class PathPattern:
    source: str
    regex: re.Pattern[str]
    anchored: bool

    def matches(self, path: str) -> bool:
        """True if ``path`` or any of its ancestor directories match."""
        parts = path.split("/")
        if not self.anchored:
            return any(self.regex.fullmatch(part) for part in parts)
        prefix = ""
        for part in parts:
            prefix = f"{prefix}/{part}" if prefix else part
            if self.regex.fullmatch(prefix):
                return True
        return False


@lru_cache(maxsize=256)
def compile_pattern(pattern: str) -> PathPattern:
    text = pattern.strip()
    if not text or text in {"/", "**", "**/"}:
        raise ValueError(f"invalid path pattern: {pattern!r}")
    text = text.rstrip("/") or text
    anchored = "/" in text
    text = text.lstrip("/")

    components = text.split("/")
    if not anchored:
        return PathPattern(pattern, re.compile(_translate_component(text)), False)

    pieces: list[str] = []
    for index, component in enumerate(components):
        last = index == len(components) - 1
        if component == "**":
            # Zero or more whole components, including their trailing slash.
            pieces.append(".*" if last else "(?:[^/]+/)*")
        else:
            pieces.append(_translate_component(component) + ("" if last else "/"))
    return PathPattern(pattern, re.compile("".join(pieces)), True)


def matches_any(path: str, patterns: Iterable[str]) -> bool:
    return any(compile_pattern(pattern).matches(path) for pattern in patterns)


def validate_patterns(patterns: Iterable[str]) -> None:
    for pattern in patterns:
        compile_pattern(pattern)
