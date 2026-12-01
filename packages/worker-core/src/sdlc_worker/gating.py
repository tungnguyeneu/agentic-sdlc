"""The real gate runner: build, style, coverage and Sonar through the stack pack (architecture §5, §5.1).

Review is an agent stage (a handler); without agents it passes here as skipped. Sonar is skipped while
`SDLC_SONAR_URL` is unset.
"""

import hashlib
from collections.abc import Callable
from pathlib import Path

from openhands.sdk.llm import LLM

from sdlc_contract.repo_config import default_project_key
from sdlc_contract.secrets import read_secret_file
from sdlc_contract.states import Stage
from sdlc_worker.agents.base import AgentUsage
from sdlc_worker.agents.openhands.runner import OpenHandsRunner
from sdlc_worker.agents.triage import MAX_TRIAGE_DIFF_CHARS, Triage, classify_failure
from sdlc_worker.gates.base import GateResult
from sdlc_worker.gates.gates import GateContext, run_build_gate, run_coverage_gate, run_style_gate
from sdlc_worker.gates.process import CommandResult, build_env, run_command
from sdlc_worker.gates.red import red_baseline, run_red_gate
from sdlc_worker.gates.sonar import run_sonar_gate
from sdlc_worker.gates.sonar_api import SonarClient
from sdlc_worker.pipeline import GateRunner, StageContext, TriageFn
from sdlc_worker.prompts import default_common_dir, load_step
from sdlc_worker.settings import WorkerSettings
from sdlc_worker.stacks.base import GateName, StackPack
from sdlc_worker.workspaces import repo_cache_dir

_GATES: dict[Stage, tuple[GateName, Callable[[GateContext], GateResult]]] = {
    Stage.BUILD: ("build", run_build_gate),
    Stage.STYLE: ("style", run_style_gate),
    Stage.COVERAGE: ("coverage", run_coverage_gate),
}


def resolve_build_tool(pack: StackPack, ctx: StageContext) -> str:
    build_tool = ctx.job.build_tool or ctx.repo_config.build_tool or pack.detect(ctx.workspace.root)
    if build_tool is None:
        raise ValueError(f"no build tool detected for stack {pack.name}")
    return build_tool


def command_env(pack: StackPack, ctx: StageContext, *, work_dir: Path, java_home: Path | None) -> dict[str, str]:
    """The scrubbed build environment with this repository's own cache (gates, agent commands, formatter)."""
    cache = repo_cache_dir(work_dir, ctx.job.repository_url)
    extra = pack.env(resolve_build_tool(pack, ctx), cache)
    return build_env(home=ctx.workspace.state_dir, java_home=java_home, extra=extra)


def _gate_context(
    pack: StackPack, ctx: StageContext, name: GateName, *, work_dir: Path, java_home: Path | None
) -> GateContext:
    build_tool = resolve_build_tool(pack, ctx)
    return GateContext(
        workspace=ctx.workspace,
        state_dir=ctx.workspace.state_dir,
        base_sha=ctx.base_sha,
        env=command_env(pack, ctx, work_dir=work_dir, java_home=java_home),
        spec=pack.gate(name, build_tool),
        wrapper=pack.wrapper(build_tool),
        source_roots=pack.source_roots,
        threshold=ctx.repo_config.coverage.threshold,
        attempt=ctx.attempt,
        branches=ctx.repo_config.coverage.branches,
    )


def sonar_lock_path(work_dir: Path, sonar_url: str, project_key: str) -> Path:
    """One lock per Sonar project on one server: the analysis read after a scan is per project, whatever the clone."""
    digest = hashlib.sha256(f"{sonar_url.rstrip('/')}\n{project_key}".encode()).hexdigest()[:32]
    return work_dir / "sonar-locks" / f"{digest}.lock"


def _sonar(pack: StackPack, ctx: StageContext, settings: WorkerSettings, *, work_dir: Path) -> GateResult:
    assert settings.sonar_url is not None
    token_file = settings.sonar_token_file
    token = read_secret_file(token_file, "Sonar token file")  # raises when missing or empty: a stage error
    assert token_file is not None
    gate_ctx = _gate_context(pack, ctx, "build", work_dir=work_dir, java_home=settings.java_home)
    project_key = ctx.repo_config.sonar.project_key or default_project_key(ctx.job.repository_url)
    branch = ctx.job.run_branch if settings.sonar_edition == "enterprise" else None
    scan = pack.sonar_scan(
        resolve_build_tool(pack, ctx),
        ctx.workspace.root,
        host_url=settings.sonar_url,
        project_key=project_key,
        token_file=token_file.resolve(),
        branch=branch,
    )
    run_id = ctx.job.run_id
    api = SonarClient(settings.sonar_url, token)
    try:
        return run_sonar_gate(
            gate_ctx,
            scan,
            api,
            project_key=project_key,
            branch=branch,
            task_timeout_s=settings.sonar_task_timeout_s,
            lock_path=sonar_lock_path(work_dir, settings.sonar_url, project_key),
            lock_timeout_s=settings.build_timeout_s,
            on_hotspots=lambda md: ctx.client.put_artifact(run_id, f"sonar-hotspots-{ctx.attempt}.md", md.encode()),
            on_warning=lambda text: ctx.client.log(run_id, Stage.SONAR, "warning", text),
        )
    finally:
        api.close()


def make_gate_runner(
    pack: StackPack, *, work_dir: Path, java_home: Path | None, settings: WorkerSettings | None = None
) -> GateRunner:
    """`settings` carries the Sonar server; without it (or without `sonar_url`) the Sonar stage is skipped."""

    def run(stage: Stage, ctx: StageContext) -> GateResult:
        if stage is Stage.REVIEW:
            return GateResult(gate="review", passed=True, summary="review: skipped (agent stages off)")
        if stage is Stage.SONAR:
            if settings is None or settings.sonar_url is None:
                return GateResult(gate="sonar", passed=True, summary="sonar: skipped (SDLC_SONAR_URL not set)")
            return _sonar(pack, ctx, settings, work_dir=work_dir)
        if stage not in _GATES:
            return GateResult(gate=stage.value, passed=True, summary=f"{stage}: not checked until M5")
        name, gate_fn = _GATES[stage]
        return gate_fn(_gate_context(pack, ctx, name, work_dir=work_dir, java_home=java_home))

    return run


class PackRedGate:
    """The red gate on the pack's build command; the baseline is cached per checkpoint SHA in the state dir."""

    def __init__(self, pack: StackPack, *, work_dir: Path, java_home: Path | None) -> None:
        self._pack = pack
        self._work_dir = work_dir
        self._java_home = java_home

    def _context(self, ctx: StageContext) -> GateContext:
        return _gate_context(self._pack, ctx, "build", work_dir=self._work_dir, java_home=self._java_home)

    def prepare(self, ctx: StageContext) -> None:
        red_baseline(self._context(ctx), ctx.workspace.head())

    def check(self, ctx: StageContext) -> GateResult:
        gate_ctx = self._context(ctx)
        baseline = red_baseline(gate_ctx, ctx.workspace.head())
        return run_red_gate(gate_ctx, baseline, self._pack.red_failure_types)


def make_red_gate(pack: StackPack, *, work_dir: Path, java_home: Path | None) -> PackRedGate:
    return PackRedGate(pack, work_dir=work_dir, java_home=java_home)


def make_formatter(
    pack: StackPack, *, work_dir: Path, java_home: Path | None
) -> Callable[[StageContext, str], CommandResult]:
    """The repo's formatter (code, not agent), run as the last step of Implement (architecture §3)."""

    def run(ctx: StageContext, name: str) -> CommandResult:
        build_tool = resolve_build_tool(pack, ctx)
        return run_command(
            pack.formatter(build_tool, name),
            cwd=ctx.workspace.root,
            env=command_env(pack, ctx, work_dir=work_dir, java_home=java_home),
            timeout_s=pack.gate("build", build_tool).timeout_s,
            log_path=ctx.workspace.state_dir / "logs" / f"formatter-{ctx.attempt}.log",
        )

    return run


def make_runner_factory(
    settings: WorkerSettings, pack: StackPack, *, work_dir: Path
) -> Callable[[StageContext, str], OpenHandsRunner]:
    """An OpenHands runner per stage attempt. The key file is read at stage start (rotation needs no restart)."""

    def make(ctx: StageContext, log_prefix: str) -> OpenHandsRunner:
        if settings.llm_model is None:
            raise ValueError("SDLC_LLM_MODEL is not set")
        return OpenHandsRunner(
            llm_model=settings.llm_model,
            api_key=read_secret_file(settings.llm_api_key_file, "LLM key file"),
            base_url=settings.llm_base_url,
            command_env=command_env(pack, ctx, work_dir=work_dir, java_home=settings.java_home),
            command_timeout_s=settings.build_timeout_s,
            state_dir=ctx.workspace.state_dir,
            log_prefix=log_prefix,
            input_cost_per_mtok=settings.llm_input_cost_per_mtok,
            output_cost_per_mtok=settings.llm_output_cost_per_mtok,
        )

    return make


def make_triage(settings: WorkerSettings, pack: StackPack | None = None) -> TriageFn | None:
    """Failure triage on a failed build gate (opt-in per repository); None while agent stages are off. Its prompts
    are the `triage` step's files (common, then `pack`'s)."""
    if settings.llm_model is None:
        return None
    model = settings.llm_model

    def triage(ctx: StageContext, gate: GateResult) -> tuple[Triage | None, AgentUsage]:
        per_mtok = 1_000_000
        llm = LLM(
            model=model,
            api_key=read_secret_file(settings.llm_api_key_file, "LLM key file"),
            base_url=settings.llm_base_url,
            usage_id="sdlc-triage",
            input_cost_per_token=None
            if settings.llm_input_cost_per_mtok is None
            else settings.llm_input_cost_per_mtok / per_mtok,
            output_cost_per_token=None
            if settings.llm_output_cost_per_mtok is None
            else settings.llm_output_cost_per_mtok / per_mtok,
        )
        diff = ctx.workspace.diff_text(ctx.base_sha, max_chars=MAX_TRIAGE_DIFF_CHARS)[0]
        common = settings.prompts_dir / "common" if settings.prompts_dir is not None else default_common_dir()
        stack = pack.prompts_dir() if pack is not None else None
        prompts = load_step("triage", common, stack, stack_name=ctx.job.stack)
        return classify_failure(
            llm, request=ctx.job.request_text, feedback_md=gate.feedback_md, diff=diff, prompts=prompts
        )

    return triage
