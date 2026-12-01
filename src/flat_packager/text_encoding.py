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
    name = PurePosixPath(rel_path).name
    if name in TEXT_FILENAMES:
        return True
    if name.startswith("README."):
        return True
    if name.lower() in TEXT_DOTFILES:
        return True
    if name.lower().startswith(".env."):
        # .env.example, .env.local, .env.production, ...
        return True
    suffix = PurePosixPath(rel_path).suffix.lower()
    return suffix in TEXT_EXTENSIONS


def should_store_as_utf8(rel_path: str, data: bytes, text_encoding: str) -> bool:
    if text_encoding not in TEXT_ENCODING_CHOICES:
        raise ValueError(f"unsupported text encoding mode: {text_encoding}")
    if text_encoding == "base64":
        return False
    if not bytes_look_like_utf8_text(data):
        return False
    if text_encoding == "utf8":
        return True
    return path_looks_like_text(rel_path)
