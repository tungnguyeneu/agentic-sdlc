"""The real gate runner: build, style and coverage through the stack pack (architecture §5).

Review and Sonar pass as placeholders until M5.
"""

from collections.abc import Callable
from pathlib import Path

from app.core.states import Stage
from app.gates.base import GateResult
from app.gates.gates import GateContext, run_build_gate, run_coverage_gate, run_style_gate
from app.gates.process import build_env
from app.stacks.base import GateName, StackPack
from app.worker.pipeline import GateRunner, StageContext
from app.worker.workspaces import repo_cache_dir

_GATES: dict[Stage, tuple[GateName, Callable[[GateContext], GateResult]]] = {
    Stage.BUILD: ("build", run_build_gate),
    Stage.STYLE: ("style", run_style_gate),
    Stage.COVERAGE: ("coverage", run_coverage_gate),
}


def make_gate_runner(pack: StackPack, *, work_dir: Path, java_home: Path | None) -> GateRunner:
    def run(stage: Stage, ctx: StageContext) -> GateResult:
        if stage not in _GATES:
            return GateResult(gate=stage.value, passed=True, summary=f"{stage}: not checked until M5")
        name, gate_fn = _GATES[stage]
        build_tool = ctx.job.build_tool or ctx.repo_config.build_tool or pack.detect(ctx.workspace.root)
        if build_tool is None:
            raise ValueError(f"no build tool detected for stack {pack.name}")
        cache = repo_cache_dir(work_dir, ctx.job.repository_url)
        gate_ctx = GateContext(
            workspace=ctx.workspace,
            state_dir=ctx.workspace.state_dir,
            base_sha=ctx.base_sha,
            env=build_env(home=ctx.workspace.state_dir, java_home=java_home, extra=pack.env(build_tool, cache)),
            spec=pack.gate(name, build_tool),
            wrapper=pack.wrapper(build_tool),
            source_roots=pack.source_roots,
            threshold=ctx.repo_config.coverage.threshold,
            attempt=ctx.attempt,
        )
        return gate_fn(gate_ctx)

    return run
