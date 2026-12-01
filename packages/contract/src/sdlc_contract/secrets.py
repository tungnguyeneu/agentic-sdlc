"""Secrets the worker reads from files (CLAUDE.md rule 4): never from environment variables."""

from pathlib import Path

from pydantic import SecretStr


class SecretFileError(ValueError):
    pass


def read_secret_file(path: Path | None, label: str = "secret file") -> SecretStr:
    """The file's content without surrounding whitespace. The error names the path, never the content."""
    try:
        value = path.read_text().strip() if path is not None else ""
    except OSError:
        value = ""
    if not value:
        raise SecretFileError(f"{label} missing or empty: {path}")
    return SecretStr(value)
