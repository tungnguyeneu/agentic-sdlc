"""ScmClient: the control plane's access to the Git host (pull requests). Never used by the worker."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class PullRequest:
    number: int
    url: str


class ScmError(Exception):
    """A Git host API call failed. The message has the method, path and status only: no headers, no token."""


class ScmClient(Protocol):
    def create_or_update_pr(self, repo_url: str, *, head: str, base: str, title: str, body: str) -> PullRequest: ...
