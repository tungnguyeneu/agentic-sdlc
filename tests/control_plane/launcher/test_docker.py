"""DockerLauncher: hardened worker containers through the Docker CLI (M8 design decision 6). No real Docker here."""

import hashlib
import stat
import subprocess
import threading
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from sdlc_contract.states import RunStatus
from sdlc_control_plane.api.main import create_app
from sdlc_control_plane.core.runs import RunService
from sdlc_control_plane.core.settings import Settings
from sdlc_control_plane.db.session import session_scope
from sdlc_control_plane.launcher.docker import DockerLauncher, instance_label
from tests.control_plane.launcher.helpers import claimed_run, load

SECRETS = {
    "llm": "llm-key-value-1234567",
    "sonar": "squ_sonarvalue12345678",
    "git": "git-push-token-12345",
    "api": "api-token-value-98765",
}


class FakeDocker:
    """Records argv; `docker wait` returns `wait_code` once `release` is set."""

    def __init__(self, wait_code: str = "0") -> None:
        self.calls: list[list[str]] = []
        self.wait_code = wait_code
        self.logs = ""
        self.release = threading.Event()
        self.release.set()

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        if argv[1] == "wait":
            self.release.wait(5)
            return subprocess.CompletedProcess(argv, 0, stdout=f"{self.wait_code}\n", stderr="")
        if argv[1] == "stop":
            self.release.set()
        if argv[1] == "logs":
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr=self.logs)
        return subprocess.CompletedProcess(argv, 0, stdout="container-id\n", stderr="")

    def verbs(self) -> list[str]:
        return [c[1] for c in self.calls]


def _settings(tmp: Path, **extra: Any) -> Settings:
    files = {}
    for name, value in SECRETS.items():
        path = tmp / "secrets-src" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(value + "\n")
        files[name] = path
    return Settings(
        _env_file=None,
        work_dir=tmp / "work",
        llm_model="openrouter/x/y",
        llm_api_key_file=files["llm"],
        sonar_url="http://127.0.0.1:9000",
        sonar_token_file=files["sonar"],
        git_token_file=files["git"],
        git_api_token_file=files["api"],
        **extra,
    )


def _launch(factory: sessionmaker[Session], tmp: Path, docker: FakeDocker, **extra: Any) -> tuple[DockerLauncher, int]:
    rid = claimed_run(factory, "http://localhost:3000/sdlc/r.git")
    launcher = DockerLauncher(factory, _settings(tmp, **extra), max_parallel=2, run=docker, uid=1000, gid=1000)
    launcher.launch(rid)
    return launcher, rid


def _run_argv(docker: FakeDocker) -> list[str]:
    return next(c for c in docker.calls if c[1] == "run")


def test_docker_run_argv_hardening(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    docker = FakeDocker()
    launcher, rid = _launch(session_factory, tmp_path, docker)
    launcher.wait_idle(5)
    argv = _run_argv(docker)
    joined = " ".join(argv)
    for flag in (
        "--detach",
        f"--name sdlc-run-{rid}",
        f"--label agentic-sdlc.run={rid}",
        "--user 1000:1000",
        "--read-only",
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
        "--pids-limit 1024",
        "--memory 4g",
        "--cpus 2",
        "--network host",
    ):
        assert flag in joined, flag
    assert argv[argv.index("agentic-sdlc-worker-java:dev") :] == [
        "agentic-sdlc-worker-java:dev",
        "sdlc-worker",
        "--run-id",
        str(rid),
        "--control-plane",
        "http://127.0.0.1:8100",
        "--token-file",
        "/run/secrets/run_token",
    ]
    key = hashlib.sha256(b"http://localhost:3000/sdlc/r.git").hexdigest()[:16]
    assert f"{tmp_path / 'work' / 'cache' / key}:/work/cache/{key}" in argv
    assert f"{tmp_path / 'work' / 'runs' / str(rid)}:/work/runs/{rid}" in argv
    assert "/var/run/docker.sock" not in joined


def test_docker_argv_has_no_secret_values(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    docker = FakeDocker()
    launcher, rid = _launch(session_factory, tmp_path, docker)
    argv = _run_argv(docker)
    token = (tmp_path / "work" / "secrets" / str(rid) / "run_token").read_text().strip()
    joined = "\n".join(argv)
    for value in (*SECRETS.values(), token):
        assert value not in joined
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
    secret_mounts = [m for m in mounts if ":/run/secrets/" in m]
    assert sorted(m.split(":")[1] for m in secret_mounts) == [
        "/run/secrets/git_token",
        "/run/secrets/llm_api_key",
        "/run/secrets/run_token",
        "/run/secrets/sonar_token",
    ]
    assert all(m.endswith(":ro") for m in secret_mounts)
    env = [argv[i + 1] for i, a in enumerate(argv) if a == "-e"]
    assert "SDLC_LLM_API_KEY_FILE=/run/secrets/llm_api_key" in env
    assert "SDLC_RUN_TOKEN_FILE=/run/secrets/run_token" in env
    assert f"SDLC_RUN_ID={rid}" in env and "SDLC_LLM_MODEL=openrouter/x/y" in env
    launcher.wait_idle(5)


def test_api_token_never_mounted(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    docker = FakeDocker()
    launcher, _ = _launch(session_factory, tmp_path, docker)
    joined = " ".join(_run_argv(docker))
    assert str(tmp_path / "secrets-src" / "api") not in joined
    assert "GIT_API_TOKEN" not in joined
    launcher.wait_idle(5)


def test_launch_issues_token_and_writes_file(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    docker = FakeDocker()
    docker.release.clear()  # the container keeps running
    launcher, rid = _launch(session_factory, tmp_path, docker)
    secrets_dir = tmp_path / "work" / "secrets" / str(rid)
    token_file = secrets_dir / "run_token"
    token = token_file.read_text().strip()
    with session_scope(session_factory) as s:
        assert RunService(s).get_run(rid).worker_token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(secrets_dir.stat().st_mode) == 0o700
    docker.release.set()
    launcher.wait_idle(5)


def test_container_crash_fails_run(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    docker = FakeDocker(wait_code="1")
    docker.logs = "starting\nworker speaks contract 2; this control plane speaks 1\n"
    launcher, rid = _launch(session_factory, tmp_path, docker)
    launcher.wait_idle(5)
    run = load(session_factory, rid)
    assert run.status == RunStatus.FAILED
    assert run.error == (
        "worker container exited with code 1: starting\nworker speaks contract 2; this control plane speaks 1"
    )
    logs = docker.calls.index(["docker", "logs", "--tail", "50", f"sdlc-run-{rid}"])
    assert logs < docker.calls.index(["docker", "rm", "-f", f"sdlc-run-{rid}"])
    assert not (tmp_path / "work" / "secrets" / str(rid)).exists()
    assert launcher.has_capacity()


def test_clean_exit_leaves_run_alone(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    docker = FakeDocker(wait_code="0")
    launcher, rid = _launch(session_factory, tmp_path, docker, worker_image_tag="t1")
    launcher.wait_idle(5)
    assert load(session_factory, rid).status == RunStatus.RUNNING  # the worker reports its own outcome
    assert "agentic-sdlc-worker-java:t1" in _run_argv(docker)


def test_capacity_and_shutdown_stops_containers(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    docker = FakeDocker()
    docker.release.clear()
    settings = _settings(tmp_path)
    launcher = DockerLauncher(session_factory, settings, max_parallel=2, run=docker, uid=1000, gid=1000)
    first = claimed_run(session_factory, "http://localhost:3000/sdlc/a.git")
    second = claimed_run(session_factory, "http://localhost:3000/sdlc/b.git")
    launcher.launch(first)
    launcher.launch(second)
    assert not launcher.has_capacity()
    launcher.shutdown(wait=False)
    stops = [c for c in docker.calls if c[1] == "stop"]
    assert sorted(c[-1] for c in stops) == [f"sdlc-run-{first}", f"sdlc-run-{second}"]
    assert all(c[2:4] == ["-t", "10"] for c in stops)
    launcher.wait_idle(5)


def test_docker_run_failure_raises_and_cleans(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    def failing(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 125, stdout="", stderr="Unable to find image")

    rid = claimed_run(session_factory, "http://localhost:3000/sdlc/r.git")
    launcher = DockerLauncher(session_factory, _settings(tmp_path), max_parallel=1, run=failing, uid=1000, gid=1000)
    try:
        launcher.launch(rid)
    except RuntimeError as exc:
        assert "docker run failed (exit 125)" in str(exc)
    else:
        raise AssertionError("expected RuntimeError")
    assert not (tmp_path / "work" / "secrets" / str(rid)).exists()
    assert launcher.has_capacity()


def test_create_app_picks_docker_launcher(
    sqlite_url: str, session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    settings = Settings(
        _env_file=None,
        database_url=sqlite_url,
        launcher="docker",
        launchers="docker",
        work_dir=tmp_path,
        dispatch_interval_s=60,
    )
    with TestClient(create_app(settings, session_factory)) as client:
        launchers = client.app.state.launcher.launchers  # type: ignore[attr-defined]
        assert list(launchers) == ["docker"] and isinstance(launchers["docker"], DockerLauncher)


def test_tmp_is_exec_and_pid1_is_init(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    """JVM native libraries and the Sonar scanner's runtimes run from /tmp; PID 1 must forward SIGTERM."""
    from sdlc_control_plane.launcher.docker import TMPFS

    docker = FakeDocker()
    launcher, _ = _launch(session_factory, tmp_path, docker)
    argv = _run_argv(docker)
    assert "--init" in argv
    assert argv[argv.index("--tmpfs") + 1] == TMPFS
    assert "exec" in TMPFS.split(":", 1)[1].split(",")
    launcher.wait_idle(5)


def test_no_stack_specific_paths_in_the_launcher(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    """Rule 9: the Java image sets its own JAVA_HOME; core code names no stack's tools or paths."""
    docker = FakeDocker()
    launcher, _ = _launch(session_factory, tmp_path, docker)
    assert "java" not in " ".join(a for a in _run_argv(docker) if a.startswith(("SDLC_", "JAVA")))
    launcher.wait_idle(5)


def test_missing_docker_cli_cleans_up(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    def missing(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("docker")

    rid = claimed_run(session_factory, "http://localhost:3000/sdlc/r.git")
    launcher = DockerLauncher(session_factory, _settings(tmp_path), max_parallel=1, run=missing, uid=1000, gid=1000)
    try:
        launcher.launch(rid)
    except RuntimeError as exc:
        assert "docker run failed" in str(exc)
    else:
        raise AssertionError("expected RuntimeError")
    assert not (tmp_path / "work" / "secrets" / str(rid)).exists()


def test_containers_stopped_at_shutdown_are_not_failed(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    """A control plane restart stops the containers (exit 137); their runs are INTERRUPTED at the next startup,
    never FAILED by the launcher."""
    docker = FakeDocker(wait_code="137")
    docker.release.clear()
    launcher, rid = _launch(session_factory, tmp_path, docker)
    launcher.shutdown(wait=True)
    assert load(session_factory, rid).status == RunStatus.RUNNING


def test_reconcile_removes_only_this_control_planes_orphans(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """After a hard crash, this control plane's containers and their secrets dirs are removed at startup (their runs
    are INTERRUPTED by the startup sweep). Containers and secrets of other control planes (another work dir or URL,
    a test run next to a live one) and of local workers are left alone."""
    calls: list[list[str]] = []

    def docker(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        out = "abc123 7\ndef456 9\n" if argv[1] == "ps" else ""
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")

    secrets = tmp_path / "work" / "secrets"
    for rid in ("7", "8"):
        (secrets / rid).mkdir(parents=True)
        (secrets / rid / "run_token").write_text("old")
    settings = _settings(tmp_path)
    launcher = DockerLauncher(session_factory, settings, max_parallel=1, run=docker, uid=1000, gid=1000)
    assert launcher.reconcile() == ["abc123", "def456"]
    ps = next(c for c in calls if c[1] == "ps")
    assert f"label={instance_label(settings)}" in ps
    assert ["docker", "rm", "-f", "abc123", "def456"] in calls
    assert not (secrets / "7").exists()
    assert (secrets / "8" / "run_token").exists()  # not a container of this control plane (a local worker)

    def no_docker(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("docker")

    quiet = DockerLauncher(session_factory, settings, max_parallel=1, run=no_docker, uid=1000, gid=1000)
    assert quiet.reconcile() == []  # never fails the control plane start


def test_containers_carry_the_instance_label(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    docker = FakeDocker()
    launcher, _ = _launch(session_factory, tmp_path, docker)
    launcher.wait_idle(5)
    argv = _run_argv(docker)
    label = instance_label(_settings(tmp_path))
    assert argv[argv.index(label) - 1] == "--label"
    other_dir = _settings(tmp_path).model_copy(update={"work_dir": tmp_path / "other"})
    other_url = _settings(tmp_path, control_plane_url="http://192.168.1.2:8100")
    assert len({label, instance_label(other_dir), instance_label(other_url)}) == 3


def test_idle_reuse_not_passed_to_containers(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    docker = FakeDocker()
    launcher, _rid = _launch(session_factory, tmp_path, docker)
    launcher.wait_idle(5)
    env = [a for a in _run_argv(docker) if a.startswith("SDLC_")]
    assert not [e for e in env if e.startswith("SDLC_WORKER_IDLE_S")]
