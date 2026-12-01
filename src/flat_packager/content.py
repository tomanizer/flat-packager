"""Encode and decode inline archive file payloads."""

from __future__ import annotations

import base64
import binascii
import hashlib
from typing import Any

INLINE_ENCODINGS = frozenset({"base64", "utf8"})


def decode_base64(path: str, content: Any) -> bytes:
    if not isinstance(content, str):
        raise ValueError(f"{path}: content must be a base64 string")
    try:
        return base64.b64decode(content.encode("ascii"), validate=True)
    except (UnicodeEncodeError, binascii.Error) as exc:
        raise ValueError(f"{path}: invalid base64 content") from exc


def file_content_bytes(path: str, record: dict[str, Any]) -> bytes:
    encoding = record.get("encoding")
    if encoding not in INLINE_ENCODINGS:
        raise ValueError(f"{path}: unsupported inline encoding {encoding!r}")

    if encoding == "base64":
        return decode_base64(path, record.get("content"))

    content = record.get("content")
    if not isinstance(content, str):
        raise ValueError(f"{path}: content must be a UTF-8 string")
    try:
        return content.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError(f"{path}: content is not valid UTF-8 text") from exc


def validate_inline_file_record(record: dict[str, Any]) -> bytes:
    """Decode an inline file record, check its size and hash, and return its content."""
    path = record.get("path")
    if not isinstance(path, str):
        raise ValueError("record path must be a string")
    encoding = record.get("encoding")
    if encoding not in INLINE_ENCODINGS:
        raise ValueError(f"{path}: unsupported encoding {encoding!r}")

    content = file_content_bytes(path, record)
    expected_size = record.get("size")
    if not isinstance(expected_size, int) or expected_size < 0:
        raise ValueError(f"{path}: invalid size {expected_size!r}")
    if len(content) != expected_size:
        raise ValueError(f"{path}: size mismatch")

    digest = hashlib.sha256(content).hexdigest()
    if digest != record.get("sha256"):
        raise ValueError(f"{path}: sha256 mismatch")
    return content
