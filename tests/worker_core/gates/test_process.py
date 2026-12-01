import os
import time
from pathlib import Path

import pytest

from sdlc_worker.gates.process import build_env, run_command


def _env(tmp: Path) -> dict[str, str]:
    return build_env(home=tmp, java_home=None, extra={})


def test_success_and_tail(tmp_path: Path) -> None:
    log = tmp_path / "logs" / "out.log"
    result = run_command(
        ["sh", "-c", "for i in $(seq 1 300); do echo line$i; done"],
        cwd=tmp_path,
        env=_env(tmp_path),
        timeout_s=10,
        log_path=log,
    )
    assert (result.exit_code, result.timed_out, result.log_path) == (0, False, log)
    lines = result.output_tail.splitlines()
    assert (lines[0], lines[-1], len(lines)) == ("line101", "line300", 200)
    assert len(log.read_text().splitlines()) == 300


def test_nonzero_exit(tmp_path: Path) -> None:
    result = run_command(
        ["sh", "-c", "echo boom >&2; exit 3"], cwd=tmp_path, env=_env(tmp_path), timeout_s=10, log_path=tmp_path / "l"
    )
    assert result.exit_code == 3
    assert "boom" in result.output_tail


def test_timeout_kills_process_group(tmp_path: Path) -> None:
    started = time.monotonic()
    result = run_command(
        ["sh", "-c", "sleep 300 & echo $! > child.pid; sleep 300"],
        cwd=tmp_path,
        env=_env(tmp_path),
        timeout_s=1,
        log_path=tmp_path / "l",
    )
    assert (result.timed_out, result.exit_code) == (True, None)
    assert time.monotonic() - started < 10
    child = int((tmp_path / "child.pid").read_text())
    deadline = time.monotonic() + 6
    while True:
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        assert time.monotonic() < deadline, "background child survived the timeout"
        time.sleep(0.1)


def test_build_env_is_scrubbed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SDLC_LLM_API_KEY", "SDLC_GIT_TOKEN", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "secret-value")
    java_home = tmp_path / "jdk"
    env = build_env(home=tmp_path, java_home=java_home, extra={"GRADLE_USER_HOME": "/c/gradle"})
    assert set(env) == {"PATH", "HOME", "LANG", "JAVA_HOME", "GRADLE_USER_HOME"}
    result = run_command(["env"], cwd=tmp_path, env=env, timeout_s=10, log_path=tmp_path / "l")
    output = result.log_path.read_text()
    assert "secret-value" not in output
    for name in ("SDLC_LLM_API_KEY", "SDLC_GIT_TOKEN", "AWS_SECRET_ACCESS_KEY"):
        assert name not in output
    assert f"HOME={tmp_path}\n" in output
    assert f"JAVA_HOME={java_home}\n" in output
    assert "LANG=C.UTF-8\n" in output
    assert env["PATH"].startswith(f"{java_home}/bin{os.pathsep}")


def test_missing_program(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        run_command(["./gradlew"], cwd=tmp_path, env=_env(tmp_path), timeout_s=10, log_path=tmp_path / "l")
