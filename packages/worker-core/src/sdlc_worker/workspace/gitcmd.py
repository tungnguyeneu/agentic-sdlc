"""The one way worker code runs git.

Every call disables hooks (`-c core.hooksPath=/dev/null`) and fsmonitor, and runs with an isolated environment:
no global or system git config, no prompts, HOME set to the run's state directory. Only PATH passes through from
the parent process. Callers put `--` before URLs and paths.
"""

import os
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

SAFE_CONFIG = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false")


class GitError(Exception):
    """A git command failed. The message names the subcommand only, never the full argv."""


def git_env(home: Path, extra_env: Mapping[str, str] | None = None) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    }
    if extra_env:
        env.update(extra_env)
    return env


def git(
    args: Sequence[str],
    *,
    cwd: Path,
    home: Path,
    extra_env: Mapping[str, str] | None = None,
    check: bool = True,
    timeout: float = 600,
) -> subprocess.CompletedProcess[bytes]:
    result = subprocess.run(
        ["git", *SAFE_CONFIG, *args],
        cwd=cwd,
        env=git_env(home, extra_env),
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if check and result.returncode != 0:
        subcommand = next((a for a in args if not a.startswith("-") and "=" not in a), "?")
        stderr = result.stderr.decode("utf-8", "replace")[-2000:]
        raise GitError(f"git {subcommand} failed (exit {result.returncode}): {stderr.strip()}")
    return result
