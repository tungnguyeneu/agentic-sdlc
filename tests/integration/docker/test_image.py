"""The Java worker image (M8 design decision 7). Opt-in: `SDLC_DOCKER_TESTS=1 uv run pytest -m docker`."""

import pytest

from tests.integration.docker.conftest import run_in

pytestmark = pytest.mark.docker


def test_image_runs_as_non_root(worker_image: str) -> None:
    assert run_in(worker_image, "id", "-u").stdout.strip() == "1000"


def test_image_has_tools(worker_image: str) -> None:
    for command in (("git", "--version"), ("rg", "--version")):
        assert run_in(worker_image, *command).returncode == 0, command
    java = run_in(worker_image, "/opt/java/openjdk/bin/java", "-version")
    assert java.returncode == 0 and 'version "21' in java.stderr
    imports = run_in(worker_image, "python", "-c", "import sdlc_worker.cli, openhands.sdk; print('ok')")
    assert imports.stdout.strip() == "ok", imports.stderr[-2000:]


def test_image_has_no_secrets_or_docker(worker_image: str) -> None:
    probe = run_in(
        worker_image,
        "sh",
        "-c",
        "command -v docker || echo no-docker; test -e /opt/app/.env && echo env || echo no-env; "
        "ls -A /run/secrets 2>/dev/null | wc -l; env",
    )
    lines = probe.stdout.splitlines()
    assert lines[:3] == ["no-docker", "no-env", "0"], probe.stdout
    assert not [line for line in lines if line.startswith("SDLC_") and ("KEY" in line or "TOKEN=" in line)]


def test_binaries_run_from_tmp_with_the_launcher_options(worker_image: str) -> None:
    import subprocess

    from sdlc_control_plane.launcher.docker import TMPFS

    probe = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--init",
            "--read-only",
            "--tmpfs",
            TMPFS,
            worker_image,
            "sh",
            "-c",
            'printf "#!/bin/sh\\necho ran\\n" > /tmp/x.sh && chmod +x /tmp/x.sh && /tmp/x.sh',
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert probe.stdout.strip() == "ran", probe.stderr


def test_worker_image_runs_the_cli(worker_image: str) -> None:
    result = run_in(worker_image, "sdlc-worker")
    assert result.returncode == 2 and "--token-file" in result.stderr


def test_worker_image_has_prompts(worker_image: str) -> None:
    script = (
        "from sdlc_worker.cli import check_prompts; from sdlc_worker.settings import WorkerSettings; "
        "check_prompts(WorkerSettings()); print('prompts ok')"
    )
    probe = run_in(worker_image, "python", "-c", script)
    assert probe.stdout.strip() == "prompts ok", probe.stderr[-2000:]
    assert run_in(worker_image, "test", "-f", "/opt/sdlc/prompts/common/plan/task.md").returncode == 0


def test_control_plane_image_has_no_worker(control_plane_image: str) -> None:
    assert run_in(control_plane_image, "python", "-c", "import sdlc_control_plane.api.main").returncode == 0
    assert run_in(control_plane_image, "python", "-c", "import sdlc_worker").returncode != 0
    assert run_in(control_plane_image, "sh", "-c", "command -v java").returncode != 0
