import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TEST_TAG = "test"


@pytest.fixture(scope="session")
def worker_image() -> str:
    """Build the Java worker image once per session (`agentic-sdlc-worker-java:test`)."""
    image = f"agentic-sdlc-worker-java:{TEST_TAG}"
    subprocess.run(["docker", "build", "--target", "worker-java", "-t", image, "."], cwd=ROOT, check=True)
    return image


def run_in(image: str, *command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "run", "--rm", "--read-only", "--tmpfs", "/tmp", image, *command],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
