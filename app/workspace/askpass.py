"""GIT_ASKPASS helper: git gets the push token from a file at push time.

The token is never in argv, environment variables, git config or the remote URL; only the file path is passed.
"""

from pathlib import Path

ASKPASS_SCRIPT = """#!/bin/sh
case "$1" in
  *Username*) printf '%s\\n' "$SDLC_GIT_USERNAME" ;;
  *) head -n 1 -- "$SDLC_GIT_TOKEN_FILE" ;;
esac
"""


def write_askpass(state_dir: Path) -> Path:
    state_dir.mkdir(parents=True, exist_ok=True)
    script = state_dir / "askpass.sh"
    script.write_text(ASKPASS_SCRIPT)
    script.chmod(0o700)
    return script
