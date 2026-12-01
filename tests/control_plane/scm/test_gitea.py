import json

import httpx
import pytest
from pydantic import SecretStr

from sdlc_control_plane.scm.base import PullRequest, ScmError
from sdlc_control_plane.scm.gitea import GiteaClient

TOKEN = "t0k3n-value"
REPO = "http://localhost:3000/sdlc/spring-sample.git"
PULLS = "/api/v1/repos/sdlc/spring-sample/pulls"


class Recorder:
    def __init__(self, pages: list[list[dict[str, object]]], post_status: int = 201) -> None:
        self.pages = pages
        self.post_status = post_status
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.method == "GET":
            page = int(request.url.params["page"])
            return httpx.Response(200, json=self.pages[page - 1] if page <= len(self.pages) else [])
        if request.method == "POST":
            return httpx.Response(self.post_status, json={"number": 5, "html_url": "http://localhost:3000/pr/5"})
        number = int(request.url.path.rsplit("/", 1)[1])
        return httpx.Response(200, json={"number": number, "html_url": f"http://localhost:3000/pr/{number}"})


def _pr(number: int, head: str, base: str = "main") -> dict[str, object]:
    return {"number": number, "head": {"ref": head}, "base": {"ref": base}, "html_url": f"u{number}"}


def _client(rec: Recorder) -> GiteaClient:
    return GiteaClient("http://localhost:3000", SecretStr(TOKEN), transport=httpx.MockTransport(rec))


def _call(client: GiteaClient, repo: str = REPO) -> PullRequest:
    return client.create_or_update_pr(repo, head="agent/wi-1", base="main", title="T", body="B")


def test_creates_pr_when_none_open() -> None:
    rec = Recorder([[]])
    assert _call(_client(rec)) == PullRequest(5, "http://localhost:3000/pr/5")
    post = rec.requests[-1]
    assert post.method == "POST"
    assert post.url.path == PULLS
    assert json.loads(post.content) == {"head": "agent/wi-1", "base": "main", "title": "T", "body": "B"}


def test_updates_existing_pr() -> None:
    rec = Recorder([[_pr(2, "other"), _pr(3, "agent/wi-1")]])
    assert _call(_client(rec)).number == 3
    assert [r.method for r in rec.requests] == ["GET", "PATCH"]
    assert rec.requests[-1].url.path == f"{PULLS}/3"
    assert json.loads(rec.requests[-1].content) == {"title": "T", "body": "B"}


def test_same_head_other_base_is_not_reused() -> None:
    rec = Recorder([[_pr(3, "agent/wi-1", base="develop")]])
    assert _call(_client(rec)).number == 5


def test_pages_until_empty() -> None:
    rec = Recorder([[_pr(1, "x")], [_pr(9, "agent/wi-1")]])
    assert _call(_client(rec)).number == 9
    assert [(r.method, r.url.params.get("page")) for r in rec.requests] == [("GET", "1"), ("GET", "2"), ("PATCH", None)]


def test_auth_header_and_owner_repo() -> None:
    rec = Recorder([[]])
    _call(_client(rec))
    assert rec.requests[0].url.path == PULLS
    assert rec.requests[0].url.params["state"] == "open"
    assert all(r.headers["authorization"] == f"token {TOKEN}" for r in rec.requests)


def test_error_has_no_token() -> None:
    rec = Recorder([[]], post_status=422)
    with pytest.raises(ScmError) as err:
        _call(_client(rec))
    assert TOKEN not in str(err.value)
    assert str(err.value) == f"POST {PULLS} -> 422"


def test_bad_repo_url() -> None:
    with pytest.raises(ScmError):
        _call(_client(Recorder([[]])), "http://localhost:3000/onlyone")
