"""Tests never touch the developer's live control plane: its work dir holds run secrets and the docker launcher's
startup cleanup acts on what it finds there (final review of sub-project A, issue 1)."""

from pathlib import Path

from sdlc_control_plane.core.settings import Settings


def test_default_work_dir_is_not_the_developers() -> None:
    live = Path.home() / ".cache" / "agentic-sdlc"
    work_dir = Settings(_env_file=None).work_dir.resolve()
    assert work_dir != live.resolve()
    assert not work_dir.is_relative_to(live.resolve())
