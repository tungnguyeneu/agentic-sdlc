"""The worker as wired for real runs: workspaces, the stack pack, gates, agents, the human loop and the push.

Used in-process by the control plane's launcher and in a container by `sdlc_worker.container`; no control-plane code.
"""

import functools
import logging
import time
from collections.abc import Callable

from app.core.settings import Settings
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
from sdlc_worker.stacks.registry import get_pack
from sdlc_worker.workspaces import local_workspace_factory

WorkerFn = Callable[[int, ControlPlaneClient], RunStatus]
MAX_NEXT_WAIT_S = 30.0
logger = logging.getLogger(__name__)


def _client_for(client: ControlPlaneClient, run_id: int) -> ControlPlaneClient:
    """The client for a run `next_run` claimed: the HTTP client is per run (same token); the in-process one is not."""
    for_run = getattr(client, "for_run", None)
    return for_run(run_id) if callable(for_run) else client


def with_idle_reuse(run_one: WorkerFn, *, idle_s: float, clock: Callable[[], float] = time.monotonic) -> WorkerFn:
    """After a run ends DONE, wait up to `idle_s` seconds for the next QUEUED run of the same work item and run it
    (`next_run` claims it through `claim_run`: one writer per branch, never another work item). `idle_s <= 0`: off."""
    if idle_s <= 0:
        return run_one

    def worker(run_id: int, client: ControlPlaneClient) -> RunStatus:
        status = run_one(run_id, client)
        while status is RunStatus.DONE:
            deadline = clock() + idle_s
            found: int | None = None
            while found is None and (remaining := deadline - clock()) > 0:
                found = client.next_run(run_id, wait_s=min(MAX_NEXT_WAIT_S, remaining))
            if found is None:
                break
            logger.info("idle worker of run %s takes run %s", run_id, found)
            run_id, client = found, _client_for(client, found)
            try:
                status = run_one(run_id, client)
            except Exception as exc:
                # The launcher only knows the first run: end this one here, while the token is still valid.
                logger.exception("worker for run %s crashed", run_id)
                try:
                    client.finish_run(run_id, RunStatus.FAILED, error=f"{type(exc).__name__}: {exc}")
                except Exception:
                    logger.warning("could not fail run %s", run_id, exc_info=True)
                return RunStatus.FAILED
        return status

    return worker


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
    run_one = functools.partial(
        run_worker,
        workspace_factory=factory,
        pack=pack,
        gate_runner=gate_runner,
        handlers=handlers,
        triage=make_triage(settings),
        human=HumanLoop(),
        publisher=publisher(settings),
    )
    return with_idle_reuse(run_one, idle_s=settings.worker_idle_s)
