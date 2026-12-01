"""Helpers every launcher and the internal API share."""

import logging

from sqlalchemy.orm import Session, sessionmaker

from sdlc_contract.secrets import read_secret_file
from sdlc_contract.states import TERMINAL, RunStatus
from sdlc_control_plane.core.runs import RunService
from sdlc_control_plane.core.settings import Settings
from sdlc_control_plane.db.session import session_scope
from sdlc_control_plane.scm.base import ScmClient
from sdlc_control_plane.scm.gitea import GiteaClient

logger = logging.getLogger(__name__)


def make_scm(settings: Settings) -> ScmClient | None:
    """The control plane's Git host client (opens PRs), or None while no API token file is set."""
    if settings.git_api_token_file is None:
        return None
    return GiteaClient(settings.git_base_url, read_secret_file(settings.git_api_token_file, "Git API token file"))


def fail_if_not_terminal(session_factory: sessionmaker[Session], run_id: int, error: str) -> None:
    """Mark a run FAILED after a crash, unless it already ended. Never raises."""
    try:
        with session_scope(session_factory) as s:
            service = RunService(s)
            if RunStatus(service.get_run(run_id).status) not in TERMINAL:
                service.transition(run_id, RunStatus.FAILED, actor="system", error=error)
    except Exception:
        logger.exception("could not mark run %s as failed", run_id)
