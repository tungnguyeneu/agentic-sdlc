"""The worker as wired for real runs: workspaces, the stack pack, gates, agents, the human loop and the push.

Used in-process by the control plane's launcher and in a container by `app.worker.container`; no control-plane code.
"""

import functools
import logging
from collections.abc import Callable

from app.core.settings import Settings
from app.core.states import RunStatus
from app.stacks.registry import get_pack
from app.worker.agent_stages import AgentStageDeps, make_agent_handlers
from app.worker.client import ControlPlaneClient
from app.worker.gating import (
    make_formatter,
    make_gate_runner,
    make_red_gate,
    make_runner_factory,
    make_triage,
    resolve_build_tool,
)
from app.worker.human import HumanLoop
from app.worker.pipeline import run_worker
from app.worker.publish import Publisher
from app.worker.workspaces import local_workspace_factory

WorkerFn = Callable[[int, ControlPlaneClient], RunStatus]
logger = logging.getLogger(__name__)


def publisher(settings: Settings) -> Publisher:
    """The bot's push token, plus every secret file the pre-push gate must keep out of a push. The API token file
    is listed too: in-process (dev) the agent could read it, as V1 has no sandbox; a worker container has no such
    file (it is never mounted) and skips it."""
    files = (
        settings.llm_api_key_file,
        settings.sonar_token_file,
        settings.git_token_file,
        settings.git_api_token_file,
    )
    return Publisher(settings.git_username, settings.git_token_file, tuple(f for f in files if f is not None))


def build_worker(settings: Settings) -> WorkerFn:
    """The real worker: git workspaces under settings.work_dir, the Java pack and its gates (V1 ships only Java).

    Plan, Tests, Implement and Review run agents when SDLC_LLM_MODEL is set (with optional failure triage);
    otherwise Plan, Tests and Implement stay dummies and Review is skipped. Sonar runs when SDLC_SONAR_URL is set.
    """
    factory = local_workspace_factory(
        settings.work_dir, author_name=settings.git_author_name, author_email=settings.git_author_email
    )
    pack = get_pack("java", timeout_s=settings.build_timeout_s)
    work_dir, java_home = settings.work_dir, settings.java_home
    gate_runner = make_gate_runner(pack, work_dir=work_dir, java_home=java_home, settings=settings)
    if settings.sonar_url is None:
        logger.info("sonar stage off: SDLC_SONAR_URL not set")
    handlers = None
    if settings.llm_model is None:
        logger.info("agent stages off: SDLC_LLM_MODEL not set")
    else:
        deps = AgentStageDeps(
            runner_factory=make_runner_factory(settings, pack, work_dir=work_dir),
            pack=pack,
            build_tool=functools.partial(resolve_build_tool, pack),
            red_gate=make_red_gate(pack, work_dir=work_dir, java_home=java_home),
            formatter=make_formatter(pack, work_dir=work_dir, java_home=java_home),
        )
        handlers = make_agent_handlers(deps)
    return functools.partial(
        run_worker,
        workspace_factory=factory,
        pack=pack,
        gate_runner=gate_runner,
        handlers=handlers,
        triage=make_triage(settings),
        human=HumanLoop(),
        publisher=publisher(settings),
    )
