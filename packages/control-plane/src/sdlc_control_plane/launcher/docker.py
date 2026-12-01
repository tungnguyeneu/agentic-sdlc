"""DockerLauncher: one hardened worker container per run (architecture §12.3; M8 design decision 6).

Runs the Docker CLI on the host (never mounts the socket into a worker). The container gets the run-scoped token and
the worker's secrets as read-only files under /run/secrets/, and only non-secret settings and file paths as
environment variables. A thread waits for each container and fails the run if the worker died without reporting.
"""

import hashlib
import logging
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from sdlc_control_plane.core.runs import RunService
from sdlc_control_plane.core.settings import Settings
from sdlc_control_plane.db.session import session_scope
from sdlc_control_plane.launcher.common import fail_if_not_terminal

logger = logging.getLogger(__name__)
Runner = Callable[..., subprocess.CompletedProcess[str]]
CONTAINER_WORK = "/work"
# exec: JVM native libraries and the Sonar scanner's runtimes are unpacked to and run from /tmp (HOME is there too).
LOG_TAIL_LINES = 50  # of a failed worker, in its run error
LOG_TAIL_CHARS = 2000
TMPFS = "/tmp:rw,exec,nosuid,nodev,size=1g,mode=1777"
# Secret files the worker may read, by mount name. The Git API token (PR creation) is control-plane only: never here.
WORKER_SECRETS = {
    "llm_api_key": ("llm_api_key_file", "SDLC_LLM_API_KEY_FILE"),
    "sonar_token": ("sonar_token_file", "SDLC_SONAR_TOKEN_FILE"),
    "git_token": ("git_token_file", "SDLC_GIT_TOKEN_FILE"),
}
# Non-secret settings the worker needs, passed as environment variables.
PASSED_SETTINGS = (
    "llm_model",
    "llm_base_url",
    "llm_input_cost_per_mtok",
    "llm_output_cost_per_mtok",
    "sonar_url",
    "sonar_edition",
    "sonar_task_timeout_s",
    "build_timeout_s",
    "git_base_url",
    "git_username",
    "git_author_name",
    "git_author_email",
)


def container_name(run_id: int) -> str:
    return f"sdlc-run-{run_id}"


def repo_key(repository_url: str) -> str:
    """The per-repository cache key: the same as `repo_cache_dir` (sdlc_worker/workspaces.py)."""
    return hashlib.sha256(repository_url.encode()).hexdigest()[:16]


def instance_label(settings: Settings) -> str:
    """The label that marks this control plane's worker containers (its work dir and URL), so the startup cleanup
    never touches the containers of another control plane on the same host."""
    key = f"{settings.work_dir.resolve()}|{settings.control_plane_url}"
    return f"agentic-sdlc.instance={hashlib.sha256(key.encode()).hexdigest()[:12]}"


def docker_run_argv(
    run_id: int,
    settings: Settings,
    *,
    token_file: Path,
    run_dir: Path,
    cache_dir: Path,
    locks_dir: Path,
    cache_key: str,
    image: str,
    uid: int,
    gid: int,
) -> list[str]:
    argv = [
        settings.docker_bin,
        "run",
        "--detach",
        "--name",
        container_name(run_id),
        "--label",
        f"agentic-sdlc.run={run_id}",
        "--label",
        instance_label(settings),
        "--user",
        f"{uid}:{gid}",
        "--init",
        "--read-only",
        "--tmpfs",
        TMPFS,
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        str(settings.worker_pids),
        "--cpus",
        f"{settings.worker_cpus:g}",
        "--memory",
        settings.worker_memory,
        "--network",
        settings.docker_network,
        "-v",
        f"{run_dir}:{CONTAINER_WORK}/runs/{run_id}",
        "-v",
        f"{cache_dir}:{CONTAINER_WORK}/cache/{cache_key}",
        "-v",
        f"{locks_dir}:{CONTAINER_WORK}/sonar-locks",
        "-v",
        f"{token_file}:/run/secrets/run_token:ro",
    ]
    env: dict[str, str] = {
        "SDLC_RUN_ID": str(run_id),
        "SDLC_CONTROL_PLANE_URL": settings.control_plane_url,
        "SDLC_WORK_DIR": CONTAINER_WORK,
        "SDLC_RUN_TOKEN_FILE": "/run/secrets/run_token",
        "HOME": "/tmp/home",
    }
    for name in PASSED_SETTINGS:
        value = getattr(settings, name)
        if value is not None:
            env[f"SDLC_{name.upper()}"] = str(value)
    for mount, (attr, variable) in WORKER_SECRETS.items():
        path: Path | None = getattr(settings, attr)
        if path is not None and path.is_file():
            argv += ["-v", f"{path.resolve()}:/run/secrets/{mount}:ro"]
            env[variable] = f"/run/secrets/{mount}"
    for key, value in env.items():
        argv += ["-e", f"{key}={value}"]
    worker = ["sdlc-worker", "--run-id", str(run_id), "--control-plane", settings.control_plane_url]
    return [*argv, image, *worker, "--token-file", "/run/secrets/run_token"]


def worker_image(stack: str, tag: str) -> str:
    """The worker image of a stack: `agentic-sdlc-worker-<stack>:<tag>`."""
    return f"agentic-sdlc-worker-{stack}:{tag}"


def write_private(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(value + "\n")


class DockerLauncher:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        settings: Settings,
        *,
        max_parallel: int,
        run: Runner = subprocess.run,
        uid: int | None = None,
        gid: int | None = None,
        keep_containers: bool = False,
    ) -> None:
        self._factory = session_factory
        self._settings = settings
        self._max_parallel = max_parallel
        self._run = run
        self._uid = os.getuid() if uid is None else uid
        self._gid = os.getgid() if gid is None else gid
        self.keep_containers = keep_containers  # tests: keep the container for `docker inspect`
        self._lock = threading.Lock()
        self._running: dict[int, threading.Thread] = {}
        self._stopping = False  # set by shutdown(): stopped containers are not failures

    def has_capacity(self) -> bool:
        with self._lock:
            return len(self._running) < self._max_parallel

    def _docker(self, *args: str, timeout: float | None = 60) -> subprocess.CompletedProcess[str]:
        kwargs: dict[str, Any] = {"capture_output": True, "text": True, "check": False}
        if timeout is not None:
            kwargs["timeout"] = timeout
        return self._run([self._settings.docker_bin, *args], **kwargs)

    def _docker_quietly(self, *args: str) -> None:
        try:
            self._docker(*args)
        except (OSError, subprocess.TimeoutExpired):
            logger.warning("docker %s failed", args[0])

    def launch(self, run_id: int) -> None:
        work = self._settings.work_dir
        with session_scope(self._factory) as s:
            service = RunService(s)
            repo = service.get_run(run_id).job.work_item.repository
            url, stack = repo.url, repo.stack
            token = service.issue_worker_token(run_id)
        secrets_dir = work / "secrets" / str(run_id)
        token_file = secrets_dir / "run_token"
        write_private(token_file, token)
        key = repo_key(url)
        run_dir, cache_dir, locks_dir = work / "runs" / str(run_id), work / "cache" / key, work / "sonar-locks"
        for directory in (run_dir, cache_dir, locks_dir):
            directory.mkdir(parents=True, exist_ok=True)
        argv = docker_run_argv(
            run_id,
            self._settings,
            token_file=token_file,
            run_dir=run_dir,
            cache_dir=cache_dir,
            locks_dir=locks_dir,
            cache_key=key,
            image=worker_image(stack, self._settings.worker_image_tag),
            uid=self._uid,
            gid=self._gid,
        )
        try:
            result = self._run(argv, capture_output=True, text=True, check=False, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as exc:
            shutil.rmtree(secrets_dir, ignore_errors=True)
            self._docker_quietly("rm", "-f", container_name(run_id))  # a container that started late
            raise RuntimeError(f"docker run failed: {type(exc).__name__}") from exc
        if result.returncode != 0:
            shutil.rmtree(secrets_dir, ignore_errors=True)
            raise RuntimeError(f"docker run failed (exit {result.returncode}): {result.stderr.strip()[-500:]}")
        thread = threading.Thread(
            target=self._wait, args=(run_id, secrets_dir), name=f"docker-wait-{run_id}", daemon=True
        )
        with self._lock:
            self._running[run_id] = thread
        thread.start()

    def _wait(self, run_id: int, secrets_dir: Path) -> None:
        name = container_name(run_id)
        try:
            result = self._docker("wait", name, timeout=None)
            output = result.stdout.strip()
            code = int(output) if result.returncode == 0 and output.lstrip("-").isdigit() else -1
            if code != 0 and self._stopping:
                logger.info("worker container %s stopped at shutdown; the run is interrupted at startup", name)
            elif code != 0:
                logger.error("worker container %s exited with code %s", name, code)
                tail = self._logs_tail(name)
                error = f"worker container exited with code {code}" + (f": {tail}" if tail else "")
                fail_if_not_terminal(self._factory, run_id, error)
            if not self.keep_containers:
                self._docker("rm", "-f", name)
        except Exception:
            logger.exception("waiting for container %s failed", name)
            fail_if_not_terminal(self._factory, run_id, "worker container lost")
        finally:
            shutil.rmtree(secrets_dir, ignore_errors=True)
            with self._lock:
                self._running.pop(run_id, None)

    def _logs_tail(self, name: str) -> str:
        """The end of a failed worker's output (the worker redacts secrets in what it prints): the reason the run
        failed, for example a contract version mismatch, before `docker rm` drops the logs."""
        try:
            result = self._docker("logs", "--tail", str(LOG_TAIL_LINES), name)
        except (OSError, subprocess.TimeoutExpired):
            return ""
        text = (result.stdout or "") + (result.stderr or "")
        return text[-LOG_TAIL_CHARS:].strip()

    def reconcile(self) -> list[str]:
        """At startup: remove the worker containers this control plane left behind (a hard crash) and their secrets
        dirs. Their runs are INTERRUPTED by the startup sweep. Only containers with this control plane's instance
        label: never another control plane's. Never raises."""
        try:
            listed = self._docker(
                "ps",
                "-a",
                "--filter",
                f"label={instance_label(self._settings)}",
                "--format",
                '{{.ID}} {{.Label "agentic-sdlc.run"}}',
            )
        except (OSError, subprocess.TimeoutExpired):
            logger.warning("docker not available: no orphan containers removed")
            return []
        rows = [line.split() for line in listed.stdout.splitlines()] if listed.returncode == 0 else []
        ids = [row[0] for row in rows if row]
        if ids:
            logger.warning("removing %d orphan worker container(s)", len(ids))
            self._docker_quietly("rm", "-f", *ids)
        for row in rows:
            if len(row) == 2 and row[1].isdigit():
                shutil.rmtree(self._settings.work_dir / "secrets" / row[1], ignore_errors=True)
        return ids

    def shutdown(self, wait: bool) -> None:
        """Stop every worker container; their runs are INTERRUPTED at the next startup."""
        with self._lock:
            self._stopping = True
            running = list(self._running)
        for run_id in running:
            self._docker("stop", "-t", "10", container_name(run_id))
        if wait:
            self.wait_idle(30)

    def wait_idle(self, timeout: float) -> None:
        """Wait until no container is tracked (tests and shutdown)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                threads = list(self._running.values())
            if not threads:
                return
            threads[0].join(max(0.0, deadline - time.monotonic()))
