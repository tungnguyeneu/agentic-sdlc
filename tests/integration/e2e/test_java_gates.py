"""End to end on the real sample repository: real Gradle, JUnit, Checkstyle and JaCoCo (M3 acceptance).

Slow and networked: run with `SDLC_JAVA_TESTS=1 uv run pytest -m java`.
"""

import os
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from sdlc_contract.client import StageReport
from sdlc_contract.states import RunStatus, Stage
from sdlc_control_plane.core.settings import Settings
from sdlc_worker.gating import make_gate_runner
from sdlc_worker.pipeline import StageContext, run_worker
from sdlc_worker.stacks.registry import get_pack
from sdlc_worker.workspaces import local_workspace_factory, repo_cache_dir
from tests.conftest import REPO_ROOT
from tests.worker_core.worker.fakes import RecordingClient
from tests.worker_core.workspace.gitrepo import make_remote_from_dir

pytestmark = pytest.mark.java

SAMPLE = REPO_ROOT / "samples" / "spring-sample"
SERVICE = "src/main/java/com/example/sample/GreetingService.java"
FAST_CAPS = {"retry_caps": {"build": 1, "style": 1, "coverage": 1, "global": 2}}


def _java_home() -> Path:
    candidates = [os.environ.get("SDLC_JAVA_HOME"), str(Path.home() / ".sdkman" / "candidates" / "java" / "current")]
    for candidate in candidates:
        if candidate and (Path(candidate) / "bin" / "java").is_file():
            return Path(candidate)
    pytest.skip("no JDK found: set SDLC_JAVA_HOME")


def _edit(path: str, change: Callable[[str], str]) -> Callable[[StageContext], StageReport]:
    """An Implement stage that makes one change on its first attempt and none after (the change stays committed)."""

    def implement(ctx: StageContext) -> StageReport:
        if ctx.attempt == 1:
            target = ctx.workspace.root / path
            target.write_text(change(target.read_text()))
        return StageReport(stage=ctx.stage, passed=True)

    return implement


def _run(
    tmp: Path,
    cache: Path,
    implement: Callable[[StageContext], StageReport] | None = None,
    *,
    settings: Settings | None = None,
    config: dict[str, object] | None = None,
) -> tuple[RunStatus, RecordingClient]:
    url = make_remote_from_dir(tmp / "remote", SAMPLE)
    work = tmp / "work"
    shared = repo_cache_dir(work, url)
    shared.parent.mkdir(parents=True)
    shared.symlink_to(cache, target_is_directory=True)
    client = RecordingClient(config=config or FAST_CAPS, repository_url=url)
    pack = get_pack("java", timeout_s=900)
    status = run_worker(
        1,
        client,
        workspace_factory=local_workspace_factory(work, author_name="sdlc-bot", author_email="sdlc-bot@localhost"),
        handlers={Stage.IMPLEMENT: implement} if implement else None,
        pack=pack,
        gate_runner=make_gate_runner(pack, work_dir=work, java_home=_java_home(), settings=settings),
    )
    return status, client


def _reports(client: RecordingClient) -> dict[Stage, StageReport]:
    return {args[1].stage: args[1] for args in client.names("stage_finished")}


def _feedback(client: RecordingClient) -> str:
    artifacts = {args[1]: args[2].decode() for args in client.names("put_artifact")}
    assert "feedback-1.md" in artifacts, artifacts
    return artifacts["feedback-1.md"]


def test_gates_pass_on_main(tmp_path: Path, java_build_cache: Path) -> None:
    status, client = _run(tmp_path, java_build_cache)
    reports = _reports(client)
    assert status is RunStatus.DONE, client.calls[-1]
    match = re.fullmatch(r"tests: (\d+) run, 0 failed", reports[Stage.BUILD].summary or "")
    assert match and int(match[1]) >= 3
    assert reports[Stage.STYLE].summary == "style: 0 violation(s)"
    assert reports[Stage.COVERAGE].passed
    assert client.names("put_artifact") == []


def test_failing_test_feedback(tmp_path: Path, java_build_cache: Path) -> None:
    status, client = _run(tmp_path, java_build_cache, _edit(SERVICE, lambda s: s.replace('"Hello, "', '"Hi, "')))
    assert status is RunStatus.ESCALATED
    feedback = _feedback(client)
    assert "## Build and tests" in feedback
    assert "- com.example.sample.GreetingServiceTest.greetsByName() (failure):" in feedback
    assert "Hi, Bob!" in feedback


def test_style_violation_feedback(tmp_path: Path, java_build_cache: Path) -> None:
    def star_import(text: str) -> str:
        return text.replace("import org.springframework", "import java.util.*;\nimport org.springframework", 1)

    status, client = _run(tmp_path, java_build_cache, _edit(SERVICE, star_import))
    assert status is RunStatus.ESCALATED
    assert client.calls[-1][1][2] == "style: 1 violation(s)"
    feedback = _feedback(client)
    assert f"- {SERVICE}:3: " in feedback
    assert "[AvoidStarImport]" in feedback


def test_uncovered_code_feedback(tmp_path: Path, java_build_cache: Path) -> None:
    method = (
        "\n    public int shout(String name) {\n"
        "        String upper = name.toUpperCase();\n"
        '        String loud = upper + "!";\n'
        "        return loud.length();\n"
        "    }\n}\n"
    )

    def add_untested(text: str) -> str:
        return text.rstrip().removesuffix("}") + method

    status, client = _run(tmp_path, java_build_cache, _edit(SERVICE, add_untested))
    assert status is RunStatus.ESCALATED
    assert (client.calls[-1][1][2] or "").startswith("coverage: 0.0% of ")
    feedback = _feedback(client)
    assert "## Coverage" in feedback
    assert re.search(rf"- {re.escape(SERVICE)}: lines \d+(, \d+)+", feedback), feedback


def test_compile_error_feedback(tmp_path: Path, java_build_cache: Path) -> None:
    def break_compile(text: str) -> str:
        return text.replace(
            "    public String greet(String name) {", '    public String greet(String name) {\n        int x = "a";', 1
        )

    status, client = _run(tmp_path, java_build_cache, _edit(SERVICE, break_compile))
    assert status is RunStatus.ESCALATED
    assert _reports(client)[Stage.BUILD].summary == "no test reports found (exit code 1)"
    assert "incompatible types" in _feedback(client)
