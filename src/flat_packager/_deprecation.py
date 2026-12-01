"""Deprecation helpers for the 0.6 → 1.0 API transition. Removed in 1.0."""

from __future__ import annotations

import functools
import warnings
from collections.abc import Callable
from typing import Any, TypeVar

F = TypeVar("F", bound=Callable[..., Any])


def warn_positional(max_positional: int) -> Callable[[F], F]:
    """Warn when the wrapped function gets more than ``max_positional`` positional args."""

    def decorate(func: F) -> F:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if len(args) > max_positional:
                warnings.warn(
                    f"{func.__name__}(): passing options positionally is deprecated; "
                    "pass them as keyword arguments (required from 1.0)",
                    DeprecationWarning,
                    stacklevel=2,
                )
            return func(*args, **kwargs)

        return wrapper  # type: ignore[return-value]

    return decorate
