"""The worker as wired for real runs: workspaces, the stack pack, gates, agents, the human loop and the push.

Used in-process by the control plane's launcher and in a container by the `sdlc-worker` CLI; no control-plane code.
"""

import functools
import logging
from collections.abc import Callable
from typing import Any

from sdlc_contract.client import ControlPlaneClient
from sdlc_contract.states import RunStatus
from sdlc_worker.agent_stages import AgentStageDeps, make_agent_handlers
from sdlc_worker.gating import (
    make_formatter,
    make_gate_runner,
    make_red_gate,
    make_runner_factory,
    make_triage,
    resolve_build_tool,
)
from sdlc_worker.human import HumanLoop
from sdlc_worker.pipeline import run_worker
from sdlc_worker.publish import Publisher
from sdlc_worker.settings import WorkerSettings
from sdlc_worker.stacks.base import StackPack
from sdlc_worker.stacks.registry import get_pack
from sdlc_worker.workspaces import local_workspace_factory

WorkerFn = Callable[[int, ControlPlaneClient], RunStatus]
logger = logging.getLogger(__name__)


def publisher(settings: WorkerSettings) -> Publisher:
    """The bot's push token, plus every secret file the pre-push gate must keep out of a push."""
    files = (
        settings.llm_api_key_file,
        settings.sonar_token_file,
        settings.git_token_file,
    )
    return Publisher(settings.git_username, settings.git_token_file, tuple(f for f in files if f is not None))


def run_kwargs(settings: WorkerSettings, pack: StackPack) -> dict[str, Any]:
    """`run_worker`'s keyword arguments for one run of `pack`: gates, agent handlers, triage, human loop, push."""
    work_dir, java_home = settings.work_dir, settings.java_home
    handlers = None
    if settings.llm_model is not None:
        deps = AgentStageDeps(
            runner_factory=make_runner_factory(settings, pack, work_dir=work_dir),
            pack=pack,
            build_tool=functools.partial(resolve_build_tool, pack),
            red_gate=make_red_gate(pack, work_dir=work_dir, java_home=java_home),
            formatter=make_formatter(pack, work_dir=work_dir, java_home=java_home),
            prompts_dir=settings.prompts_dir,
        )
        handlers = make_agent_handlers(deps)
    return {
        "pack": pack,
        "gate_runner": make_gate_runner(pack, work_dir=work_dir, java_home=java_home, settings=settings),
        "handlers": handlers,
        "triage": make_triage(settings, pack),
        "human": HumanLoop(),
        "publisher": publisher(settings),
    }


def build_worker(settings: WorkerSettings) -> WorkerFn:
    """The real worker: git workspaces under settings.work_dir, and per run the job's stack pack and its gates.

    Plan, Tests, Implement and Review run agents when SDLC_LLM_MODEL is set (with optional failure triage);
    otherwise Plan, Tests and Implement stay dummies and Review is skipped. Sonar runs when SDLC_SONAR_URL is set.
    """
    factory = local_workspace_factory(
        settings.work_dir, author_name=settings.git_author_name, author_email=settings.git_author_email
    )
    if settings.sonar_url is None:
        logger.info("sonar stage off: SDLC_SONAR_URL not set")
    if settings.llm_model is None:
        logger.info("agent stages off: SDLC_LLM_MODEL not set")

    def worker(run_id: int, client: ControlPlaneClient) -> RunStatus:
        pack = get_pack(client.get_job(run_id).stack, timeout_s=settings.build_timeout_s)
        return run_worker(run_id, client, workspace_factory=factory, **run_kwargs(settings, pack))

    return worker
