"""Helpers for the command-line tools' terminal output."""

from __future__ import annotations

import sys
from collections.abc import Callable

EXIT_INTERRUPTED = 130  # 128 + SIGINT, as shells report it


def printable(value: object) -> str:
    """``value`` as text with every non-printable character escaped.

    Archive paths, symlink targets and header fields come from the archive,
    which may be hostile: printed raw, an escape sequence or a carriage return
    in them could rewrite what the terminal shows. Escaping also keeps lone
    surrogates (from non-UTF-8 names) from failing ``print``.
    """
    text = str(value)
    if text.isprintable():
        return text
    return "".join(char if char.isprintable() else _escape(char) for char in text)


def _escape(char: str) -> str:
    code = ord(char)
    if code <= 0xFF:
        return f"\\x{code:02x}"
    if code <= 0xFFFF:
        return f"\\u{code:04x}"
    return f"\\U{code:08x}"


def print_error(exc: BaseException) -> None:
    print(f"error: {printable(exc)}", file=sys.stderr)


def run_main(main: Callable[[], int]) -> int:
    """Run a command's ``main``, turning Ctrl-C into a short message and exit 130."""
    try:
        return main()
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return EXIT_INTERRUPTED
