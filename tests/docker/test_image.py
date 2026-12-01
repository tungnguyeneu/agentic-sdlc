"""The Java worker image (M8 design decision 7). Opt-in: `SDLC_DOCKER_TESTS=1 uv run pytest -m docker`."""

import pytest

from tests.docker.conftest import run_in

pytestmark = pytest.mark.docker


def test_image_runs_as_non_root(worker_image: str) -> None:
    assert run_in(worker_image, "id", "-u").stdout.strip() == "1000"


def test_image_has_tools(worker_image: str) -> None:
    for command in (("git", "--version"), ("rg", "--version")):
        assert run_in(worker_image, *command).returncode == 0, command
    java = run_in(worker_image, "/opt/java/openjdk/bin/java", "-version")
    assert java.returncode == 0 and 'version "21' in java.stderr
    imports = run_in(worker_image, "python", "-c", "import app.worker.container, openhands.sdk; print('ok')")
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
