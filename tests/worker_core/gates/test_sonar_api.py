"""The SonarQube Web API client, against a mock transport (no server)."""

from collections.abc import Callable
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from sdlc_worker.gates.sonar_api import SonarClient, SonarError, SonarHotspot, SonarIssue

TOKEN = "squ_SECRET123"
Handler = Callable[[httpx.Request], httpx.Response]


def _client(handler: Handler) -> SonarClient:
    return SonarClient("http://sonar.local", SecretStr(TOKEN), transport=httpx.MockTransport(handler))


def _json(body: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=body)


def test_wait_for_task_polls_until_success() -> None:
    statuses = iter(["PENDING", "IN_PROGRESS", "SUCCESS"])
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _json({"task": {"id": "T1", "status": next(statuses), "componentKey": "k"}})

    _client(handler).wait_for_task("T1", timeout_s=5, poll_s=0, project_key="k")
    assert len(seen) == 3
    assert seen[0].url.path == "/api/ce/task" and seen[0].url.params["id"] == "T1"


def test_wait_for_task_failed_and_timeout() -> None:
    failed = _client(lambda r: _json({"task": {"status": "FAILED", "errorMessage": "boom"}}))
    with pytest.raises(SonarError, match="analysis task FAILED: boom"):
        failed.wait_for_task("T1", timeout_s=5, poll_s=0, project_key="k")
    pending = _client(lambda r: _json({"task": {"status": "PENDING"}}))
    with pytest.raises(SonarError, match="analysis task still PENDING after 0.05s"):
        pending.wait_for_task("T1", timeout_s=0.05, poll_s=0.01, project_key="k")


def test_open_issues_maps_paths_from_components() -> None:
    body = {
        "total": 2,
        "issues": [
            {
                "key": "I1",
                "rule": "java:S1068",
                "message": "Remove unused field",
                "component": "k:src/main/A.java",
                "line": 5,
                "textRange": {"startLine": 5, "endLine": 7},
                "impacts": [
                    {"softwareQuality": "MAINTAINABILITY", "severity": "LOW"},
                    {"softwareQuality": "RELIABILITY", "severity": "HIGH"},
                ],
            },
            {"key": "I2", "rule": "java:S100", "message": "m", "component": "k:pom.xml", "severity": "MINOR"},
        ],
        "components": [{"key": "k:src/main/A.java", "path": "src/main/A.java"}, {"key": "k", "qualifier": "TRK"}],
    }
    issues, total = _client(lambda r: _json(body)).open_issues("k", None)
    assert total == 2
    assert issues[0] == SonarIssue("I1", "java:S1068", "Remove unused field", "src/main/A.java", 5, 7, "HIGH")
    assert issues[1] == SonarIssue("I2", "java:S100", "m", "pom.xml", None, None, "MINOR")


def test_issues_paging_cap() -> None:
    pages: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        pages.append(request.url.params["p"])
        assert request.url.params["resolved"] == "false" and request.url.params["ps"] == "500"
        issue = {"key": "I", "rule": "r", "message": "m", "component": "k:A.java", "line": 1}
        return _json({"total": 50000, "issues": [issue] * 500, "components": []})

    issues, total = _client(handler).open_issues("k", None)
    assert (len(pages), total, len(issues)) == (20, 50000, 10000)


def test_hotspots_403_is_none() -> None:
    assert _client(lambda r: _json({"errors": [{"msg": "Insufficient privileges"}]}, 403)).hotspots("k", None) is None
    body = {
        "hotspots": [{"key": "H1", "ruleKey": "java:S2068", "message": "pw", "component": "k:A.java", "line": 3}],
        "components": [{"key": "k:A.java", "path": "A.java"}],
    }
    assert _client(lambda r: _json(body)).hotspots("k", None) == [SonarHotspot("H1", "java:S2068", "pw", "A.java", 3)]


def test_quality_gate_reads_new_coverage() -> None:
    body = {
        "projectStatus": {
            "status": "OK",
            "conditions": [
                {"metricKey": "new_violations", "errorThreshold": "0"},
                {"metricKey": "new_coverage", "errorThreshold": "80"},
            ],
        }
    }
    assert _client(lambda r: _json(body)).quality_gate("k", None) == ("OK", 80.0)
    assert _client(lambda r: _json({"projectStatus": {"status": "NONE"}})).quality_gate("k", None) == ("NONE", None)


def test_client_errors_never_contain_token() -> None:
    with pytest.raises(SonarError) as unauthorized:
        _client(lambda r: _json({"errors": []}, 401)).open_issues("k", None)
    assert "401" in str(unauthorized.value) and "api/issues/search" in str(unauthorized.value)

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot connect with {request.headers['authorization']}")

    with pytest.raises(SonarError) as down:
        _client(unreachable).quality_gate("k", None)
    for exc in (unauthorized.value, down.value):
        assert TOKEN not in str(exc) and TOKEN not in repr(exc.__cause__ or "")
    with pytest.raises(SonarError, match="not JSON"):
        _client(lambda r: httpx.Response(200, text="<html>")).quality_gate("k", None)
    with pytest.raises(SonarError, match="redirect"):
        _client(lambda r: httpx.Response(302, headers={"location": "http://evil/"})).quality_gate("k", None)


def test_response_too_large() -> None:
    big = httpx.Response(200, content=b"[" + b" " * (10 * 1024 * 1024 + 1) + b"]")
    with pytest.raises(SonarError, match="response too large"):
        _client(lambda r: big).quality_gate("k", None)


def test_bearer_header_and_branch_param() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/api/issues/search":
            return _json({"total": 0, "issues": [], "components": []})
        return _json({"projectStatus": {"status": "OK"}})

    client = _client(handler)
    client.open_issues("k", "agent/wi-1")
    client.quality_gate("k", "agent/wi-1")
    assert all(r.headers["authorization"] == f"Bearer {TOKEN}" for r in seen)
    assert [r.url.params["branch"] for r in seen] == ["agent/wi-1", "agent/wi-1"]
    assert seen[0].url.params["componentKeys"] == "k" and seen[1].url.params["projectKey"] == "k"


def test_preflight_checks_status_and_token() -> None:
    def server(status: str, valid: bool) -> SonarClient:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/system/status":
                return _json({"status": status})
            assert request.url.path == "/api/authentication/validate"
            return _json({"valid": valid})

        return _client(handler)

    server("UP", True).preflight()
    with pytest.raises(SonarError, match="server status is DOWN"):
        server("DOWN", True).preflight()
    with pytest.raises(SonarError, match="token not valid"):
        server("UP", False).preflight()
    with pytest.raises(SonarError, match="api/system/status: HTTP 503"):
        _client(lambda r: _json({}, 503)).preflight()


def test_wait_for_task_rejects_other_project() -> None:
    other = _client(lambda r: _json({"task": {"status": "SUCCESS", "componentKey": "other"}}))
    with pytest.raises(SonarError, match="analysis task is for project other, not k"):
        other.wait_for_task("T1", timeout_s=5, poll_s=0, project_key="k")
    ours = _client(lambda r: _json({"task": {"status": "SUCCESS", "componentKey": "k"}}))
    ours.wait_for_task("T1", timeout_s=5, poll_s=0, project_key="k")


def test_open_issues_total_from_paging_or_error() -> None:
    issue = {"key": "I", "rule": "r", "message": "m", "component": "k:A.java", "line": 1}
    paged = _client(lambda r: _json({"paging": {"total": 1}, "issues": [issue], "components": []}))
    assert paged.open_issues("k", None)[1] == 1
    missing = _client(lambda r: _json({"issues": [issue], "components": []}))
    with pytest.raises(SonarError, match="api/issues/search: unexpected response"):
        missing.open_issues("k", None)
