"""Red gate on the real sample repository with hand-written tests and stubs (no LLM). Slow: `-m java`."""

from pathlib import Path

import pytest

from sdlc_contract.states import Stage
from sdlc_worker.gating import make_red_gate
from sdlc_worker.pipeline import StageContext
from sdlc_worker.workspaces import local_workspace_factory, repo_cache_dir
from sdlc_worker_java.pack import JavaPack
from tests.integration.e2e.test_java_gates import SAMPLE, _java_home
from tests.worker_core.worker.fakes import RecordingClient
from tests.worker_core.workspace.gitrepo import make_remote_from_dir

pytestmark = pytest.mark.java

PACKAGE = "src/{tree}/java/com/example/sample"
STUB = """package com.example.sample;

public class FarewellService {
    public String farewell(String name) {
        BODY
    }
}
"""
TEST = """package com.example.sample;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class FarewellServiceTest {
    @Test
    void saysGoodbye() {
        assertEquals("Goodbye, Bob!", new FarewellService().farewell("Bob"));
    }
}
"""


def _context(tmp: Path, cache: Path) -> tuple[StageContext, Path]:
    url = make_remote_from_dir(tmp / "remote", SAMPLE)
    work = tmp / "work"
    shared = repo_cache_dir(work, url)
    shared.parent.mkdir(parents=True)
    shared.symlink_to(cache, target_is_directory=True)
    client = RecordingClient(repository_url=url)
    ws = local_workspace_factory(work, author_name="sdlc-bot", author_email="sdlc-bot@localhost")(client.job)
    ws.clone(url, "main")
    ctx = StageContext(job=client.job, stage=Stage.TESTS, client=client, workspace=ws, base_sha=ws.head())
    return ctx, work


def _write(root: Path, body: str, test: str = TEST) -> None:
    main = root / PACKAGE.format(tree="main")
    (main / "FarewellService.java").write_text(STUB.replace("BODY", body))
    (root / PACKAGE.format(tree="test") / "FarewellServiceTest.java").write_text(test)


def _gate(tmp: Path, cache: Path, body: str, test: str = TEST):  # type: ignore[no-untyped-def]
    ctx, work = _context(tmp, cache)
    red = make_red_gate(JavaPack(timeout_s=900), work_dir=work, java_home=_java_home())
    red.prepare(ctx)
    _write(ctx.workspace.root, body, test)
    return red.check(ctx)


def test_red_gate_accepts_failing_new_test(tmp_path: Path, java_build_cache: Path) -> None:
    result = _gate(tmp_path, java_build_cache, 'throw new UnsupportedOperationException("not implemented");')
    assert result.passed, result.feedback_md
    assert result.summary == "red: 1 new test(s) failing as expected"


def test_red_gate_rejects_passing_new_test(tmp_path: Path, java_build_cache: Path) -> None:
    result = _gate(tmp_path, java_build_cache, 'return "Goodbye, " + name + "!";')
    assert not result.passed
    assert result.summary == "red: 1 new test(s) pass before implementation"
    assert "com.example.sample.FarewellServiceTest.saysGoodbye()" in result.feedback_md


def test_red_gate_compile_error(tmp_path: Path, java_build_cache: Path) -> None:
    broken = TEST.replace("new FarewellService()", "new MissingService()")
    result = _gate(tmp_path, java_build_cache, 'throw new UnsupportedOperationException("not implemented");', broken)
    assert not result.passed
    assert result.summary == "no test reports found (exit code 1)"
    assert "MissingService" in result.feedback_md
