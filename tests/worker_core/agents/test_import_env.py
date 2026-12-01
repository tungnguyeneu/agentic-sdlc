"""Importing the agent engine must not change the process environment from a `.env` file (CLAUDE.md rule 4):
LiteLLM calls `load_dotenv()` at import unless LITELLM_MODE is PRODUCTION."""

import os
import subprocess
import sys

from tests.conftest import REPO_ROOT

PROBE = """
import dotenv
calls = []
dotenv.load_dotenv = lambda *a, **k: calls.append(1)
import sdlc_worker.agents.openhands.runner
import os
print(len(calls), os.environ.get("LITELLM_MODE"), os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP"))
"""


def test_importing_runner_does_not_load_dotenv() -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LITELLM_", "SDLC_"))}
    out = subprocess.run(
        [sys.executable, "-c", PROBE], cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=True
    ).stdout.split()
    assert out == ["0", "PRODUCTION", "True"]
