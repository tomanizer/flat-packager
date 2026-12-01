"""Helpers for the command-line tools' terminal output."""

from __future__ import annotations

import functools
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


def warn(message: str) -> None:
    print(f"warning: {printable(message)}", file=sys.stderr)


def print_error(exc: BaseException) -> None:
    print(f"error: {printable(exc)}", file=sys.stderr)


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{size} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    raise AssertionError("unreachable")  # pragma: no cover


def run_main(main: Callable[[], int]) -> Callable[[], int]:
    """Decorate a command's ``main``: an ``OSError`` or ``ValueError`` becomes
    an ``error:`` line and exit status 1, and Ctrl-C becomes ``interrupted``
    and exit status 130, instead of a traceback."""

    @functools.wraps(main)
    def wrapper() -> int:
        try:
            return main()
        except KeyboardInterrupt:
            print("interrupted", file=sys.stderr)
            return EXIT_INTERRUPTED
        except (OSError, ValueError) as exc:
            print_error(exc)
            return 1

    return wrapper
