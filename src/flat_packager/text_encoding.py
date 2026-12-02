"""Detect text files suitable for UTF-8 archive storage."""

from __future__ import annotations

from pathlib import PurePosixPath

TEXT_EXTENSIONS = frozenset(
    {
        ".c",
        ".cfg",
        ".conf",
        ".cpp",
        ".css",
        ".csv",
        ".env",
        ".gitattributes",
        ".gitignore",
        ".go",
        ".h",
        ".hpp",
        ".html",
        ".ini",
        ".java",
        ".js",
        ".json",
        ".jsx",
        ".kt",
        ".lock",
        ".lua",
        ".md",
        ".mjs",
        ".php",
        ".pl",
        ".properties",
        ".py",
        ".pyi",
        ".rb",
        ".rs",
        ".rst",
        ".scala",
        ".sh",
        ".sql",
        ".svg",
        ".swift",
        ".toml",
        ".ts",
        ".tsx",
        ".txt",
        ".xml",
        ".yaml",
        ".yml",
        ".zsh",
    }
)

TEXT_FILENAMES = frozenset(
    {
        "CODEOWNERS",
        "Dockerfile",
        "LICENSE",
        "Makefile",
        "README",
        "requirements.txt",
    }
)

# Dotfiles have no suffix as far as PurePosixPath is concerned
# (PurePosixPath(".gitignore").suffix == ""), so match them by exact name.
TEXT_DOTFILES = frozenset(
    {
        ".bashrc",
        ".clang-format",
        ".dockerignore",
        ".editorconfig",
        ".env",
        ".eslintignore",
        ".eslintrc",
        ".flake8",
        ".gitattributes",
        ".gitignore",
        ".gitmodules",
        ".mailmap",
        ".npmignore",
        ".npmrc",
        ".nvmrc",
        ".prettierignore",
        ".prettierrc",
        ".pylintrc",
        ".python-version",
        ".tool-versions",
        ".zshrc",
    }
)

TEXT_ENCODING_CHOICES = frozenset({"base64", "auto", "utf8"})


def bytes_look_like_utf8_text(data: bytes) -> bool:
    if b"\x00" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def path_looks_like_text(rel_path: str) -> bool:
    name = rel_path.rpartition("/")[2]
    if name in TEXT_FILENAMES:
        return True
    if name.startswith("README."):
        return True
    if name.lower() in TEXT_DOTFILES:
        return True
    if name.lower().startswith(".env."):
        # .env.example, .env.local, .env.production, ...
        return True
    dot = name.rfind(".")
    if dot <= 0:
        return False
    # name[dot:] is PurePath.suffix (or "." for "name.", never a text
    # extension) except for names starting with "..", where it varies by Python version.
    suffix = PurePosixPath(name).suffix if name.startswith("..") else name[dot:]
    return suffix.lower() in TEXT_EXTENSIONS


def is_text_candidate(rel_path: str, text_encoding: str) -> bool:
    """Whether ``text_encoding`` lets this path be stored as UTF-8 text, if its
    content turns out to be text."""
    if text_encoding == "base64":
        return False
    return text_encoding == "utf8" or path_looks_like_text(rel_path)


def should_store_as_utf8(rel_path: str, data: bytes, text_encoding: str) -> bool:
    if text_encoding not in TEXT_ENCODING_CHOICES:
        raise ValueError(f"unsupported text encoding mode: {text_encoding}")
    return is_text_candidate(rel_path, text_encoding) and bytes_look_like_utf8_text(data)
