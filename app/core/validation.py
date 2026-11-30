"""Validation of values that reach git: repository URLs and branch names.

Used at the API edge and again by the workspace before any git process starts.
"""

import re
from urllib.parse import urlsplit

ALLOWED_SCHEMES = frozenset({"https", "http", "ssh", "file"})
_BRANCH_CHARS = re.compile(r"^[A-Za-z0-9._/-]{1,255}$")


class InvalidInput(ValueError):
    pass


def validate_repo_url(url: str) -> str:
    """Return the URL unchanged, or raise InvalidInput. Credentials never belong in a URL."""
    if not url or url.startswith("-") or "::" in url:
        raise InvalidInput("repository URL is not allowed")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise InvalidInput("repository URL contains whitespace or control characters")
    parts = urlsplit(url)
    if parts.scheme not in ALLOWED_SCHEMES:
        raise InvalidInput("repository URL scheme must be https, http, ssh or file")
    if parts.password is not None:
        raise InvalidInput("repository URL must not contain a password")
    if parts.scheme == "file":
        if parts.netloc not in ("", "localhost") or not parts.path.strip("/"):
            raise InvalidInput("file URL must be file:///absolute/path")
        return url
    if not parts.hostname:
        raise InvalidInput("repository URL has no host")
    if parts.scheme in ("http", "https") and parts.username is not None:
        raise InvalidInput("http(s) repository URL must not contain a user name")
    return url


def validate_branch_name(name: str) -> str:
    """A safe subset of `git check-ref-format --branch`."""
    if not _BRANCH_CHARS.fullmatch(name):
        raise InvalidInput("branch name has invalid characters or length")
    if name.startswith(("-", "/")) or name.endswith(("/", ".")) or ".." in name or "//" in name:
        raise InvalidInput("branch name is not a valid git ref")
    for component in name.split("/"):
        if component.startswith(".") or component.endswith(".lock"):
            raise InvalidInput("branch name is not a valid git ref")
    return name


def run_branch_name(work_item_id: int) -> str:
    """One run branch per work item: its jobs share the branch and the PR (architecture §7)."""
    return f"agent/wi-{work_item_id}"
