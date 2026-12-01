"""The Sonar gate with a scripted scan and a mock server: lock, scan, wait, read, verdict, clean-up."""

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from sdlc_worker.gates.gates import GateContext
from sdlc_worker.gates.process import build_env
from sdlc_worker.gates.sonar import repo_lock, run_sonar_gate
from sdlc_worker.gates.sonar_api import SonarClient, SonarError
from sdlc_worker.stacks.base import GateSpec, SonarScan
from sdlc_worker.workspace.git import GitWorkspace
from tests.worker_core.workspace.gitrepo import SAMPLE_FILES, make_remote

TOKEN = "squ_SECRET123"
APP = "src/main/java/com/example/App.java"
REPORT = "build/sonar/report-task.txt"


@pytest.fixture
def ws(tmp_path: Path) -> GitWorkspace:
    url = make_remote(tmp_path / "remote", SAMPLE_FILES)
    workspace = GitWorkspace(tmp_path / "repo", tmp_path / "state", author_name="b", author_email="b@localhost")
    workspace.clone(url, "main")
    (workspace.root / "gradlew").write_text("#!/bin/sh\n")
    return workspace


def _ctx(ws: GitWorkspace, base: str, threshold: float = 0.9) -> GateContext:
    state = ws.root.parent / "state"
    return GateContext(
        workspace=ws,
        state_dir=state,
        base_sha=base,
        env=build_env(home=state, java_home=None, extra={}),
        spec=GateSpec(argv=("false",), reports=(), timeout_s=30),
        wrapper="gradlew",
        source_roots=("src/main/java",),
        threshold=threshold,
        attempt=1,
    )


SUPPRESSIONS = (("**/*.java", r"NOSONAR"), ("build.gradle", r"\bsonar"))


def _scan(script: str | None = None) -> SonarScan:
    default = f"mkdir -p build/sonar .sonar && echo x > .sonar/model.json && printf 'ceTaskId=T1\\n' > {REPORT}"
    argv = ("sh", "-c", script or default)
    return SonarScan(
        gate=GateSpec(argv=argv, reports=(REPORT,), timeout_s=30),
        scan_outputs=(".sonar", ".scannerwork"),
        suppressions=SUPPRESSIONS,
    )


def _server(
    issues: list[dict[str, Any]] | None = None, **overrides: Callable[[httpx.Request], httpx.Response]
) -> SonarClient:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/")
        if path in overrides:
            return overrides[path](request)
        if path == "api/system/status":
            return httpx.Response(200, json={"status": "UP"})
        if path == "api/authentication/validate":
            return httpx.Response(200, json={"valid": True})
        if path == "api/ce/task":
            return httpx.Response(200, json={"task": {"status": "SUCCESS", "componentKey": "k"}})
        if path == "api/issues/search":
            body = issues or []
            return httpx.Response(200, json={"total": len(body), "issues": body, "components": []})
        if path == "api/hotspots/search":
            return httpx.Response(200, json={"hotspots": [], "components": []})
        return httpx.Response(200, json={"projectStatus": {"status": "OK"}})

    return SonarClient("http://sonar.local", SecretStr(TOKEN), transport=httpx.MockTransport(handler))


def _change(ws: GitWorkspace) -> str:
    base = ws.head()
    app = ws.root / APP
    app.write_text(app.read_text() + "// a\n// b\n")  # lines 4 and 5
    ws.stage_all()
    ws.commit_checkpoint("implement")
    return base


def _gate(ws: GitWorkspace, base: str, api: SonarClient, tmp_path: Path, **kwargs: Any) -> Any:
    hotspots: list[str] = []
    warnings: list[str] = []
    result = run_sonar_gate(
        kwargs.pop("ctx", None) or _ctx(ws, base),
        kwargs.pop("scan", None) or _scan(),
        api,
        project_key="k",
        branch=None,
        task_timeout_s=kwargs.pop("task_timeout_s", 5),
        lock_path=tmp_path / "cache" / "sonar.lock",
        lock_timeout_s=5,
        on_hotspots=hotspots.append,
        on_warning=warnings.append,
    )
    return result, hotspots, warnings


def _issue(line: int) -> dict[str, Any]:
    return {"key": f"I{line}", "rule": "java:S1068", "message": "unused", "component": f"k:{APP}", "line": line}


def test_sonar_gate_passes_and_cleans_scan_outputs(ws: GitWorkspace, tmp_path: Path) -> None:
    result, _, _ = _gate(ws, _change(ws), _server(), tmp_path)
    assert (result.gate, result.passed) == ("sonar", True)
    assert result.summary == "sonar: 0 issue(s) on changed lines (quality gate OK)"
    assert not (ws.root / ".sonar").exists()


def test_sonar_gate_fails_on_changed_line_issue(ws: GitWorkspace, tmp_path: Path) -> None:
    result, _, _ = _gate(ws, _change(ws), _server([_issue(4), _issue(1)]), tmp_path)
    assert (result.passed, result.summary) == (False, "sonar: 1 issue(s) on changed lines")
    assert f"- {APP}:4: unused [java:S1068]" in result.feedback_md
    assert f"{APP}:1:" not in result.feedback_md


def test_sonar_gate_scan_failure_is_gate_failure(ws: GitWorkspace, tmp_path: Path) -> None:
    result, _, _ = _gate(ws, _change(ws), _server(), tmp_path, scan=_scan("mkdir .scannerwork; echo broken; exit 1"))
    assert not result.passed and "broken" in result.feedback_md
    assert not (ws.root / ".scannerwork").exists()


@pytest.mark.parametrize(
    ("override", "message"),
    [
        (
            {"api/ce/task": lambda r: httpx.Response(200, json={"task": {"status": "FAILED", "errorMessage": "x"}})},
            "analysis task FAILED",
        ),
        ({"api/ce/task": lambda r: httpx.Response(200, json={"task": {"status": "PENDING"}})}, "still PENDING"),
        ({"api/issues/search": lambda r: httpx.Response(401)}, "HTTP 401"),
    ],
)
def test_sonar_gate_server_errors(ws: GitWorkspace, tmp_path: Path, override: Any, message: str) -> None:
    with pytest.raises(SonarError, match=message) as error:
        _gate(ws, _change(ws), _server(**override), tmp_path, task_timeout_s=0.05)
    assert TOKEN not in str(error.value)
    assert not (ws.root / ".sonar").exists()


def test_sonar_gate_unreachable(ws: GitWorkspace, tmp_path: Path) -> None:
    api = SonarClient("http://127.0.0.1:9", SecretStr(TOKEN), timeout_s=1)
    with pytest.raises(SonarError) as error:
        _gate(ws, _change(ws), api, tmp_path)
    assert TOKEN not in str(error.value)


def test_sonar_gate_hotspots_artifact_and_403_warning(ws: GitWorkspace, tmp_path: Path) -> None:
    body = {
        "hotspots": [{"key": "H", "ruleKey": "java:S2068", "message": "pw", "component": f"k:{APP}", "line": 5}],
        "components": [],
    }
    _, hotspots, warnings = _gate(
        ws, _change(ws), _server(**{"api/hotspots/search": lambda r: httpx.Response(200, json=body)}), tmp_path
    )
    assert len(hotspots) == 1 and f"{APP}:5: pw" in hotspots[0] and warnings == []
    _, hotspots, warnings = _gate(
        ws, ws.head(), _server(**{"api/hotspots/search": lambda r: httpx.Response(403)}), tmp_path
    )
    assert hotspots == [] and any("hotspots" in w and "403" in w for w in warnings)


def test_sonar_gate_warns_on_coverage_threshold_below_sonar(ws: GitWorkspace, tmp_path: Path) -> None:
    status = {"projectStatus": {"status": "OK", "conditions": [{"metricKey": "new_coverage", "errorThreshold": "80"}]}}
    api = _server(**{"api/qualitygates/project_status": lambda r: httpx.Response(200, json=status)})
    base = _change(ws)
    _, _, warnings = _gate(ws, base, api, tmp_path, ctx=_ctx(ws, base, threshold=0.75))
    assert any("coverage.threshold 75%" in w and "new_coverage 80%" in w for w in warnings)


def test_sonar_lock_serializes(tmp_path: Path) -> None:
    lock = tmp_path / "cache" / "sonar.lock"
    order: list[str] = []
    held = threading.Event()

    def first() -> None:
        with repo_lock(lock, timeout_s=5):
            order.append("a-in")
            held.set()
            time.sleep(0.3)
            order.append("a-out")

    thread = threading.Thread(target=first)
    thread.start()
    held.wait()
    with repo_lock(lock, timeout_s=5, poll_s=0.05):
        order.append("b-in")
    thread.join()
    assert order == ["a-in", "a-out", "b-in"]
    busy = pytest.raises(SonarError, match="sonar lock busy after 0.2s")
    with repo_lock(lock, timeout_s=5), busy, repo_lock(lock, timeout_s=0.2, poll_s=0.05):
        pass


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"api/system/status": lambda r: httpx.Response(200, json={"status": "DOWN"})}, "server status is DOWN"),
        ({"api/authentication/validate": lambda r: httpx.Response(200, json={"valid": False})}, "token not valid"),
    ],
)
def test_sonar_gate_preflight_errors_before_scan(ws: GitWorkspace, tmp_path: Path, override: Any, message: str) -> None:
    """A down server or a bad token is a stage error before the scan, never a scan failure sent to Implement."""
    marker = tmp_path / "scanned"
    with pytest.raises(SonarError, match=message):
        _gate(ws, _change(ws), _server(**override), tmp_path, scan=_scan(f"touch {marker}"))
    assert not marker.exists()


def test_sonar_gate_rejects_new_suppressions(ws: GitWorkspace, tmp_path: Path) -> None:
    base = ws.head()
    app = ws.root / APP
    app.write_text(app.read_text() + "int x = 1; // NOSONAR\n")  # line 4
    (ws.root / "build.gradle").write_text("sonar { properties { property 'sonar.exclusions', 'src/**' } }\n")
    ws.stage_all()
    ws.commit_checkpoint("implement")
    marker = tmp_path / "scanned"
    result, _, _ = _gate(ws, base, _server(), tmp_path, scan=_scan(f"touch {marker}"))
    assert (result.passed, result.summary) == (False, "sonar: 2 suppression(s) or Sonar setting(s) on changed lines")
    assert f"- {APP}:4: int x = 1; // NOSONAR" in result.feedback_md
    assert "- build.gradle:1: sonar { properties" in result.feedback_md
    assert not marker.exists()


def test_sonar_gate_ignores_unchanged_suppressions(ws: GitWorkspace, tmp_path: Path) -> None:
    app = ws.root / APP
    app.write_text(app.read_text() + "int x = 1; // NOSONAR\n")
    ws.stage_all()
    ws.commit_checkpoint("base")
    result, _, _ = _gate(ws, _change(ws), _server(), tmp_path)
    assert result.passed
