"""SonarQube Web API client for the Sonar gate (architecture §5.1). Responses are untrusted input.

The token goes only into the `Authorization: Bearer` header of requests to the configured server. Redirects are
refused (the header must never follow one), bodies are size-capped, and error messages name the endpoint and status,
never the token.
"""

import json
import time
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import SecretStr

MAX_RESPONSE_BYTES = 10 * 1024 * 1024
PAGE_SIZE = 500
MAX_PAGES = 20  # the API serves at most 10,000 issues
_IMPACT_ORDER = {"INFO": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "BLOCKER": 4}


class SonarError(Exception):
    """The server could not answer: a stage error, not feedback for the implementer."""


@dataclass(frozen=True)
class SonarIssue:
    key: str
    rule: str
    message: str
    path: str | None  # repository-relative
    start_line: int | None
    end_line: int | None
    severity: str


@dataclass(frozen=True)
class SonarHotspot:
    key: str
    rule: str
    message: str
    path: str | None
    line: int | None


def _paths(body: dict[str, Any]) -> dict[str, str]:
    paths = {c["key"]: c["path"] for c in body.get("components", []) if isinstance(c, dict) and "path" in c}
    return {str(k): str(v) for k, v in paths.items()}


def _path(component: str, paths: dict[str, str], project_key: str) -> str | None:
    if component in paths:
        return paths[component]
    prefix = f"{project_key}:"
    return component[len(prefix) :] if component.startswith(prefix) else None


def _severity(issue: dict[str, Any]) -> str:
    impacts = [str(i.get("severity", "")) for i in issue.get("impacts", []) if isinstance(i, dict)]
    if impacts:
        return max(impacts, key=lambda s: _IMPACT_ORDER.get(s, -1))
    return str(issue.get("severity", ""))


def _int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


class SonarClient:
    def __init__(
        self,
        base_url: str,
        token: SecretStr,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout_s: float = 30,
    ) -> None:
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token.get_secret_value()}"},
            transport=transport,
            timeout=timeout_s,
            follow_redirects=False,
        )

    def close(self) -> None:
        self._client.close()

    def _get(self, endpoint: str, params: dict[str, str]) -> dict[str, Any]:
        try:
            request = self._client.build_request("GET", f"/{endpoint}", params=params)
            response = self._client.send(request, stream=True)
            try:
                if response.is_redirect:
                    raise SonarError(f"{endpoint}: unexpected redirect (HTTP {response.status_code})")
                if response.status_code != 200:
                    raise SonarError(f"{endpoint}: HTTP {response.status_code}")
                body = bytearray()
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > MAX_RESPONSE_BYTES:
                        raise SonarError(f"{endpoint}: response too large")
            finally:
                response.close()
        except httpx.HTTPError as exc:
            raise SonarError(f"{endpoint}: {type(exc).__name__}") from None
        try:
            data = json.loads(bytes(body))
        except ValueError:
            raise SonarError(f"{endpoint}: response is not JSON") from None
        if not isinstance(data, dict):
            raise SonarError(f"{endpoint}: unexpected response")
        return data

    def preflight(self) -> None:
        """The server is up and accepts the token: checked before the scan, so a down server or a revoked token is a
        stage error, not a failed scan sent back to Implement."""
        try:
            status = str(self._get("api/system/status", {})["status"])
            valid = self._get("api/authentication/validate", {})["valid"]
        except (KeyError, TypeError):
            raise SonarError("preflight: unexpected response") from None
        if status != "UP":
            raise SonarError(f"server status is {status[:40]}")
        if valid is not True:
            raise SonarError("token not valid for the Sonar server")

    def wait_for_task(self, task_id: str, *, timeout_s: float, project_key: str, poll_s: float = 2.0) -> None:
        """Wait for the analysis task; it must belong to `project_key` (a repo cannot point us at another analysis)."""
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                task = self._get("api/ce/task", {"id": task_id})["task"]
                status = str(task["status"])
            except (KeyError, TypeError):
                raise SonarError("api/ce/task: unexpected response") from None
            if status == "SUCCESS":
                component = str(task.get("componentKey", ""))
                if component != project_key:
                    raise SonarError(f"analysis task is for project {component[:100]}, not {project_key}")
                return
            if status in ("FAILED", "CANCELED"):
                raise SonarError(f"analysis task {status}: {task.get('errorMessage', '')}".rstrip(": "))
            if time.monotonic() >= deadline:
                raise SonarError(f"analysis task still {status} after {timeout_s:g}s")
            time.sleep(min(poll_s, max(0.0, deadline - time.monotonic())))

    @staticmethod
    def _branch(params: dict[str, str], branch: str | None) -> dict[str, str]:
        return {**params, "branch": branch} if branch else params

    def open_issues(self, project_key: str, branch: str | None) -> tuple[list[SonarIssue], int]:
        issues: list[SonarIssue] = []
        total = 0
        for page in range(1, MAX_PAGES + 1):
            params = {"componentKeys": project_key, "resolved": "false", "ps": str(PAGE_SIZE), "p": str(page)}
            body = self._get("api/issues/search", self._branch(params, branch))
            try:
                paging = body.get("paging")
                total = int(paging["total"] if isinstance(paging, dict) and "total" in paging else body["total"])
                raw = body["issues"]
                paths = _paths(body)
                for issue in raw:
                    text_range = issue.get("textRange") or {}
                    start = _int_or_none(text_range.get("startLine")) or _int_or_none(issue.get("line"))
                    end = _int_or_none(text_range.get("endLine")) or start
                    issues.append(
                        SonarIssue(
                            key=str(issue["key"]),
                            rule=str(issue.get("rule", "")),
                            message=str(issue.get("message", "")),
                            path=_path(str(issue.get("component", "")), paths, project_key),
                            start_line=start,
                            end_line=end,
                            severity=_severity(issue),
                        )
                    )
            except (KeyError, TypeError, ValueError, AttributeError):
                raise SonarError("api/issues/search: unexpected response") from None
            if not raw or page * PAGE_SIZE >= total:
                break
        return issues, total

    def hotspots(self, project_key: str, branch: str | None) -> list[SonarHotspot] | None:
        """Hotspots, or None when the token may not read them (HTTP 403: e.g. an analysis token)."""
        params = self._branch({"project": project_key, "ps": str(PAGE_SIZE)}, branch)
        try:
            body = self._get("api/hotspots/search", params)
        except SonarError as exc:
            if str(exc).endswith("HTTP 403"):
                return None
            raise
        try:
            paths = _paths(body)
            return [
                SonarHotspot(
                    key=str(h["key"]),
                    rule=str(h.get("ruleKey", "")),
                    message=str(h.get("message", "")),
                    path=_path(str(h.get("component", "")), paths, project_key),
                    line=_int_or_none(h.get("line")),
                )
                for h in body["hotspots"]
            ]
        except (KeyError, TypeError, AttributeError):
            raise SonarError("api/hotspots/search: unexpected response") from None

    def quality_gate(self, project_key: str, branch: str | None) -> tuple[str, float | None]:
        """The quality gate status and the `new_coverage` error threshold, when the gate has one."""
        body = self._get("api/qualitygates/project_status", self._branch({"projectKey": project_key}, branch))
        try:
            status = body["projectStatus"]
            threshold: float | None = None
            for condition in status.get("conditions", []):
                if condition.get("metricKey") == "new_coverage":
                    threshold = float(condition["errorThreshold"])
            return str(status["status"]), threshold
        except (KeyError, TypeError, ValueError, AttributeError):
            raise SonarError("api/qualitygates/project_status: unexpected response") from None
