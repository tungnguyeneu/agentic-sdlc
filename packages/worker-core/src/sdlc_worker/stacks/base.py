"""The `StackPack` interface (architecture §3.1). Core code asks the pack; it never hard-codes a stack's tools."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from sdlc_contract.states import Stage

GateName = Literal["build", "style", "coverage"]


@dataclass(frozen=True)
class GateSpec:
    argv: tuple[str, ...]
    reports: tuple[str, ...]  # globs relative to the repository root
    timeout_s: float


@dataclass(frozen=True)
class SonarScan:
    gate: GateSpec  # the scan command; reports: the scanner's report-task.txt
    scan_outputs: tuple[str, ...]  # repo-root directories the scanner leaves behind, deleted after the scan
    # (path glob, regex) pairs: a changed line matching one silences Sonar (a suppression marker in code, Sonar
    # settings in a build file) and fails the gate
    suppressions: tuple[tuple[str, str], ...] = ()


class StackPack(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def image_name(self) -> str:
        """The worker image for this stack (`DockerLauncher` adds the tag)."""
        ...

    @property
    def ignorable(self) -> tuple[str, ...]: ...

    def prompts_dir(self) -> Path | None:
        """The stack's prompt files (`<step>/profile.yaml|system.md|task.md|rules/*.md`), shipped with the pack;
        they replace or add to `prompts/common`. None: the common prompts only."""
        ...

    @property
    def source_roots(self) -> tuple[str, ...]: ...

    @property
    def red_failure_types(self) -> tuple[str, ...]:
        """Exception types a new test may fail with before implementation (assertions, the stub's exception)."""
        ...

    @property
    def stub_body(self) -> str:
        """The body of a not-yet-implemented method (the not-implemented convention, architecture §3.1)."""
        ...

    @property
    def dependency_files(self) -> tuple[str, ...]:
        """Build files whose changes are flagged for the pre-PR approval."""
        ...

    def detect(self, root: Path) -> str | None:
        """The build tool used by the repository at `root`, or None."""
        ...

    def allowlist(self, stage: Stage) -> tuple[str, ...]: ...

    def protected(self, stage: Stage) -> tuple[str, ...]: ...

    def gate(self, name: GateName, build_tool: str) -> GateSpec: ...

    def wrapper(self, build_tool: str) -> str:
        """Repository-relative path of the build wrapper the gate commands use."""
        ...

    def agent_commands(self, build_tool: str) -> tuple[tuple[str, ...], ...]:
        """Command prefixes an agent's `run_command` may start with (the build wrapper, read-only git)."""
        ...

    def formatter(self, build_tool: str, name: str) -> tuple[str, ...]:
        """The argv of the configured formatter (e.g. spotless); ValueError for an unknown one."""
        ...

    def sonar_scan(
        self, build_tool: str, root: Path, *, host_url: str, project_key: str, token_file: Path, branch: str | None
    ) -> SonarScan:
        """The Sonar scan (architecture §5.1): imports the coverage gate's report; the token is read from
        `token_file` by the build, never passed in argv or the environment. ValueError when not supported."""
        ...

    def env(self, build_tool: str, cache_dir: Path) -> dict[str, str]:
        """Build-tool cache variables pointing into the repository's own cache directory."""
        ...
