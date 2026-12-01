"""LocalLauncher: one `sdlc-worker` subprocess per run (dev), talking to the control plane over HTTP."""

import json
import os
import stat
import sys
import time
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from sdlc_contract.states import RunStatus
from sdlc_control_plane.core.queue import recover_on_startup
from sdlc_control_plane.core.settings import Settings
from sdlc_control_plane.db.session import session_scope
from sdlc_control_plane.launcher.local import LocalLauncher
from tests.control_plane.launcher.helpers import claimed_run, load

RECORD = """
import json, os, stat, sys
args = sys.argv[1:]
token = args[args.index("--token-file") + 1]
out = {"argv": args, "mode": stat.S_IMODE(os.stat(token).st_mode),
       "env": {k: v for k, v in os.environ.items() if k.startswith("SDLC_")}, "token": open(token).read().strip()}
open(os.environ["RECORD_TO"], "w").write(json.dumps(out))
"""


def _launcher(factory: sessionmaker[Session], tmp: Path, script: str, **extra: object) -> LocalLauncher:
    path = tmp / "fake_worker.py"
    path.write_text(script)
    settings = Settings(
        _env_file=None,
        work_dir=tmp / "work",
        local_worker_cmd=extra.pop("local_worker_cmd", f"{sys.executable} {path}"),
        llm_model="m",
        llm_api_key_file=tmp / "llm.key",
        database_url="postgresql+psycopg://u:dbsecret@h/db",
        **extra,  # type: ignore[arg-type]
    )
    return LocalLauncher(factory, settings, max_parallel=2)


def _wait_until(check: object, timeout_s: float = 10) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline and not check():  # type: ignore[operator]
        time.sleep(0.05)


def test_local_launch_passes_run_and_token_file(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    rid = claimed_run(session_factory)
    record = tmp_path / "record.json"
    os.environ["RECORD_TO"] = str(record)
    try:
        launcher = _launcher(session_factory, tmp_path, RECORD)
        launcher.launch(rid)
        _wait_until(record.exists)
        launcher.shutdown(wait=True)
    finally:
        del os.environ["RECORD_TO"]
    got = json.loads(record.read_text())
    argv = got["argv"]
    assert argv[:2] == ["--run-id", str(rid)]
    assert argv[argv.index("--control-plane") + 1] == "http://127.0.0.1:8100"
    assert got["mode"] == 0o600
    assert got["env"]["SDLC_LLM_MODEL"] == "m"
    assert got["env"]["SDLC_LLM_API_KEY_FILE"] == str(tmp_path / "llm.key")
    assert got["env"]["SDLC_WORK_DIR"] == str(tmp_path / "work")
    assert got["token"] not in "".join(got["env"].values())
    assert not any("dbsecret" in v for v in got["env"].values())
    assert "SDLC_DATABASE_URL" not in got["env"]
    assert not (tmp_path / "work" / "secrets" / str(rid)).exists()  # removed when the worker exited


def test_local_worker_that_cannot_start_fails_run(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    missing = claimed_run(session_factory)
    launcher = _launcher(session_factory, tmp_path, "", local_worker_cmd="/nonexistent/sdlc-worker")
    launcher.launch(missing)
    run = load(session_factory, missing)
    assert run.status == RunStatus.FAILED
    assert run.error is not None and "/nonexistent/sdlc-worker" in run.error

    crashing = claimed_run(session_factory, "file:///crash.git")
    launcher = _launcher(session_factory, tmp_path, "import sys\nprint('boom', file=sys.stderr)\nsys.exit(3)\n")
    launcher.launch(crashing)
    _wait_until(lambda: load(session_factory, crashing).status == RunStatus.FAILED)
    launcher.shutdown(wait=True)
    run = load(session_factory, crashing)
    assert run.status == RunStatus.FAILED
    assert run.error is not None and run.error.startswith("worker exited 3") and "boom" in run.error


def test_shutdown_terminates_local_workers(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    rid = claimed_run(session_factory)
    pid_file = tmp_path / "pid"
    script = f"import os, time\nopen({str(pid_file)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)\n"
    launcher = _launcher(session_factory, tmp_path, script)
    launcher.launch(rid)
    _wait_until(pid_file.exists)
    pid = int(pid_file.read_text())
    started = time.monotonic()
    launcher.shutdown(wait=True)
    assert time.monotonic() - started < 15
    try:
        os.kill(pid, 0)
        alive = True
    except ProcessLookupError:
        alive = False
    assert not alive
    assert load(session_factory, rid).status == RunStatus.RUNNING  # not failed: the control plane stopped
    with session_scope(session_factory) as s:
        recover_on_startup(s)
    assert load(session_factory, rid).status == RunStatus.INTERRUPTED


def test_worker_log_is_private(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    rid = claimed_run(session_factory)
    launcher = _launcher(session_factory, tmp_path, "print('hello')\n")
    launcher.launch(rid)
    log = tmp_path / "work" / "logs" / f"run-{rid}.log"
    _wait_until(lambda: log.exists() and "hello" in log.read_text())
    launcher.shutdown(wait=True)
    assert stat.S_IMODE(log.stat().st_mode) == 0o600
