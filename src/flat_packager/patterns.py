"""Gitignore-style path pattern matching for --exclude (and friends).

Semantics, applied to archive-relative POSIX paths such as ``pkg/src/a.py``:

* A pattern without a ``/`` (ignoring trailing ``/``) matches any single
  path component, so ``node_modules`` or ``*.pyc`` match at any depth.
* A pattern containing a ``/`` is anchored to the repository root. A leading
  ``/`` is allowed and only anchors.
* ``*`` and ``?`` never match ``/``; ``[...]`` is a character class (``[!...]``
  or ``[^...]`` negates; ``-`` first or last and ``]`` first are literal).
  ``**`` as a whole component matches zero or more components (one or more
  when it is the last component). Backslash has no special meaning.
* A trailing ``/`` is accepted and ignored (it does not restrict the match to
  directories). Other whitespace is significant.
* A pattern that matches a directory also matches everything below it.

Matching is done one path component at a time with a linear-time glob
matcher, so no pattern can cause catastrophic backtracking.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache


class _Star:
    def __repr__(self) -> str:
        return "STAR"


class _Any:
    def __repr__(self) -> str:
        return "ANY"


_STAR = _Star()
_ANY = _Any()

# A component pattern is a tuple of tokens. Each token is _STAR, _ANY, a
# literal one-character string, or a character class (negate, chars, ranges).
CharClass = tuple[bool, frozenset[str], tuple[tuple[str, str], ...]]
Token = _Star | _Any | str | CharClass
Component = tuple[Token, ...]


def _parse_class(text: str, start: int) -> tuple[CharClass, int] | None:
    """Parse a ``[...]`` class whose ``[`` is at ``start - 1``.

    Returns the class and the index after its ``]``, or None if unclosed.
    """
    i = start
    negate = i < len(text) and text[i] in "!^"
    if negate:
        i += 1
    chars: set[str] = set()
    ranges: list[tuple[str, str]] = []
    first = True
    while i < len(text):
        char = text[i]
        if char == "]" and not first:
            # Only a closed class is a class; an unclosed '[' is a literal, so
            # ranges are validated here rather than as they are read.
            for low, high in ranges:
                if low > high:
                    raise ValueError(f"empty character range {low}-{high}")
            return (negate, frozenset(chars), tuple(ranges)), i + 1
        first = False
        if i + 2 < len(text) and text[i + 1] == "-" and text[i + 2] != "]":
            ranges.append((char, text[i + 2]))
            i += 3
        else:
            chars.add(char)
            i += 1
    return None


def _tokenise(component: str) -> Component:
    tokens: list[Token] = []
    i = 0
    while i < len(component):
        char = component[i]
        i += 1
        if char == "*":
            if not tokens or tokens[-1] is not _STAR:
                tokens.append(_STAR)
        elif char == "?":
            tokens.append(_ANY)
        elif char == "[":
            parsed = _parse_class(component, i)
            if parsed is None:
                tokens.append("[")
            else:
                tokens.append(parsed[0])
                i = parsed[1]
        else:
            tokens.append(char)
    return tuple(tokens)


def _token_matches(token: Token, char: str) -> bool:
    if isinstance(token, _Any):
        return True
    if isinstance(token, str):
        return token == char
    if isinstance(token, _Star):
        return False  # stars are handled by _glob_match
    negate, chars, ranges = token
    hit = char in chars or any(low <= char <= high for low, high in ranges)
    return hit != negate


def _glob_match(tokens: Component, name: str) -> bool:
    """Match one path component. O(len(tokens) * len(name)), no recursion."""
    t = n = 0
    star_t = -1
    star_n = 0
    while n < len(name):
        if t < len(tokens) and tokens[t] is _STAR:
            star_t, star_n = t, n
            t += 1
        elif t < len(tokens) and _token_matches(tokens[t], name[n]):
            t += 1
            n += 1
        elif star_t >= 0:
            # Let the last star absorb one more character and retry after it.
            t = star_t + 1
            star_n += 1
            n = star_n
        else:
            return False
    while t < len(tokens) and tokens[t] is _STAR:
        t += 1
    return t == len(tokens)


@dataclass(frozen=True)
class PathPattern:
    source: str
    components: tuple[Component | None, ...]  # None stands for "**"
    anchored: bool

    def matches(self, path: str) -> bool:
        """True if ``path`` or any of its ancestor directories match."""
        parts = path.split("/")
        if not self.anchored:
            tokens = self.components[0]
            assert tokens is not None
            return any(_glob_match(tokens, part) for part in parts)

        # positions = how many leading path parts the pattern so far can consume.
        positions = {0}
        last = len(self.components) - 1
        for index, tokens in enumerate(self.components):
            if tokens is None:
                lowest = min(positions) + (1 if index == last else 0)
                positions = set(range(lowest, len(parts) + 1))
            else:
                positions = {
                    p + 1 for p in positions if p < len(parts) and _glob_match(tokens, parts[p])
                }
            if not positions:
                return False
        # Any non-empty matched prefix is the path itself or one of its ancestors.
        return max(positions) >= 1


@lru_cache(maxsize=256)
def compile_pattern(pattern: str) -> PathPattern:
    text = pattern.rstrip("/")
    anchored = "/" in text
    text = text.lstrip("/")
    components = text.split("/")
    if not text or all(component == "**" for component in components):
        raise ValueError(f"invalid path pattern: {pattern!r} (it would match everything)")
    try:
        if not anchored:
            return PathPattern(pattern, (_tokenise(text),), False)
        compiled = tuple(
            None if component == "**" else _tokenise(component) for component in components
        )
    except ValueError as exc:
        raise ValueError(f"invalid path pattern {pattern!r}: {exc}") from None
    return PathPattern(pattern, compiled, True)


def matches_any(path: str, patterns: Iterable[str]) -> bool:
    return any(compile_pattern(pattern).matches(path) for pattern in patterns)


def validate_patterns(patterns: Iterable[str]) -> None:
    for pattern in patterns:
        compile_pattern(pattern)
