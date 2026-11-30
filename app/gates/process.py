"""Run a gate's build command: own process group, timeout with group kill, merged output to a log file.

Commands run with a scrubbed environment (`build_env`): nothing from the parent process except `PATH`, so no
`SDLC_*` settings and no tokens reach the build (architecture §12.2).
"""

import contextlib
import os
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

TERM_GRACE_S = 5.0
TAIL_READ_BYTES = 1024 * 1024


@dataclass(frozen=True)
class CommandResult:
    exit_code: int | None  # None when the command timed out
    timed_out: bool
    duration_s: float
    output_tail: str
    log_path: Path


def build_env(*, home: Path, java_home: Path | None, extra: Mapping[str, str]) -> dict[str, str]:
    path = os.environ.get("PATH", os.defpath)
    env = {"HOME": str(home), "LANG": "C.UTF-8"}
    if java_home is not None:
        env["JAVA_HOME"] = str(java_home)
        path = f"{java_home / 'bin'}{os.pathsep}{path}"
    env["PATH"] = path
    env.update(extra)
    return env


def _kill_group(pgid: int, sig: signal.Signals) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, sig)


def _tail(log_path: Path, lines: int) -> str:
    with log_path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        fh.seek(max(0, fh.tell() - TAIL_READ_BYTES))
        data = fh.read()
    return "\n".join(data.decode("utf-8", errors="replace").splitlines()[-lines:])


def run_command(
    argv: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout_s: float,
    log_path: Path,
    tail_lines: int = 200,
) -> CommandResult:
    """Never raises on a non-zero exit. Raises `FileNotFoundError` when `argv[0]` does not exist."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with log_path.open("wb") as log:
        proc = subprocess.Popen(
            list(argv),
            cwd=cwd,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        timed_out = False
        try:
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_group(proc.pid, signal.SIGTERM)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=TERM_GRACE_S)
        # Children left in the group (forked test JVMs, background jobs) never outlive the gate.
        _kill_group(proc.pid, signal.SIGKILL)
        proc.wait()
    return CommandResult(
        exit_code=None if timed_out else proc.returncode,
        timed_out=timed_out,
        duration_s=time.monotonic() - started,
        output_tail=_tail(log_path, tail_lines),
        log_path=log_path,
    )
