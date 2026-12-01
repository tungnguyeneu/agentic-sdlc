"""Gitea implementation of ScmClient (REST API v1)."""

from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr

from sdlc_control_plane.scm.base import PullRequest, ScmError

PAGE_SIZE = 50


def owner_repo(repo_url: str) -> tuple[str, str]:
    segments = [s for s in urlsplit(repo_url).path.split("/") if s]
    if len(segments) < 2:
        raise ScmError("repository URL must end with <owner>/<repo>")
    return segments[-2], segments[-1].removesuffix(".git")


class GiteaClient:
    def __init__(
        self,
        base_url: str,
        token: SecretStr,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"token {token.get_secret_value()}", "Accept": "application/json"},
            transport=transport,
            timeout=timeout,
        )

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        response = self._http.request(method, path, **kwargs)
        if not response.is_success:
            raise ScmError(f"{method} {path} -> {response.status_code}")
        return response.json()

    def create_or_update_pr(self, repo_url: str, *, head: str, base: str, title: str, body: str) -> PullRequest:
        owner, repo = owner_repo(repo_url)
        pulls = f"/api/v1/repos/{owner}/{repo}/pulls"
        page = 1
        while True:
            items = self._request("GET", pulls, params={"state": "open", "page": page, "limit": PAGE_SIZE})
            if not items:
                break
            for pr in items:
                if pr["head"]["ref"] == head and pr["base"]["ref"] == base:
                    updated = self._request("PATCH", f"{pulls}/{pr['number']}", json={"title": title, "body": body})
                    return PullRequest(int(updated["number"]), str(updated["html_url"]))
            page += 1
        created = self._request("POST", pulls, json={"head": head, "base": base, "title": title, "body": body})
        return PullRequest(int(created["number"]), str(created["html_url"]))

    def close(self) -> None:
        self._http.close()
