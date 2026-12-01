"""LauncherRouter: hands each claimed run to the launcher it asked for (`run.launcher`)."""

from collections.abc import Mapping

from sqlalchemy.orm import Session, sessionmaker

from sdlc_control_plane.core.runs import RunService
from sdlc_control_plane.db.session import session_scope
from sdlc_control_plane.launcher.base import RunLauncher
from sdlc_control_plane.launcher.common import fail_if_not_terminal


class LauncherRouter:
    def __init__(self, session_factory: sessionmaker[Session], launchers: Mapping[str, RunLauncher]) -> None:
        self._factory = session_factory
        self._launchers = dict(launchers)

    @property
    def launchers(self) -> Mapping[str, RunLauncher]:
        return dict(self._launchers)

    def has_capacity(self) -> bool:
        """Only when every launcher has room: the dispatcher claims a run before it knows which launcher it needs."""
        return all(launcher.has_capacity() for launcher in self._launchers.values())

    def launch(self, run_id: int) -> None:
        with session_scope(self._factory) as s:
            name = RunService(s).get_run(run_id).launcher
        launcher = self._launchers.get(name)
        if launcher is None:
            fail_if_not_terminal(self._factory, run_id, f"launcher {name} is not enabled on this control plane")
            return
        launcher.launch(run_id)

    def shutdown(self, wait: bool) -> None:
        for launcher in self._launchers.values():
            launcher.shutdown(wait)
