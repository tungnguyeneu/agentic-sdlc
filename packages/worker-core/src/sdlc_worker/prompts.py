"""Agent prompts as files (architecture §4): `prompts/common/<step>/` in the repository, then the stack pack's
`prompts/<step>/`. Both ship in the worker image.

Per step: `profile.yaml` (tools, iterations, version), `system.md` (role prompt), `task.md` (the user message, a
`string.Template` with the step's `${placeholders}`) and `rules/*.md` (extra rules appended to the system prompt).
A stack file replaces the common file of the same name; rules accumulate, common first, each layer in name order.
Only `task.md` is a template: `system.md` and rules are used verbatim, so `$` in them needs no escaping.
"""

import hashlib
import string
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml

from sdlc_worker.agents.profiles import AgentProfile

STEPS: tuple[str, ...] = ("plan", "tests", "implement", "review", "triage")
_COMMON_SECTIONS = frozenset({"request", "plan_path", "previous", "feedback"})
STEP_VARIABLES: Mapping[str, frozenset[str]] = {
    "plan": _COMMON_SECTIONS | {"plan_schema", "paths"},
    "tests": _COMMON_SECTIONS | {"plan", "stub_body", "build"},
    "implement": _COMMON_SECTIONS | {"plan", "build"},
    "review": _COMMON_SECTIONS | {"plan_block", "run_base", "changed", "diff_block", "truncated_note", "criteria"},
    "triage": frozenset({"request", "failure", "diff"}),
}
FILES = ("profile.yaml", "system.md", "task.md")


class PromptError(Exception):
    """A step's prompt files are missing or invalid; the message names the file."""


@dataclass(frozen=True)
class StepPrompts:
    step: str
    profile: AgentProfile
    system: str
    task: string.Template
    files: tuple[tuple[str, str], ...]  # (layer/step/file, sha256), in the order they were read

    def render(self, **values: str) -> str:
        """The task text; every placeholder the step allows and `values` leaves out becomes empty."""
        return self.task.substitute({name: "" for name in STEP_VARIABLES[self.step]} | values)

    def hashes_line(self) -> str:
        return ", ".join(f"{name}={digest[:12]}" for name, digest in self.files)


def default_common_dir() -> Path:
    """`prompts/common` of the repository checkout this package runs from (images set SDLC_PROMPTS_DIR instead)."""
    return Path(__file__).resolve().parents[4] / "prompts" / "common"


def _pick(step: str, name: str, layers: list[tuple[str, Path]]) -> tuple[str, Path]:
    found = None
    for label, root in layers:
        path = root / step / name
        if path.is_file():
            found = (f"{label}/{step}/{name}", path)
    if found is None:
        tried = ", ".join(str(root / step / name) for _, root in layers)
        raise PromptError(f"{step}: no {name} (looked in {tried})")
    return found


def load_step(step: str, common: Path, stack: Path | None, *, stack_name: str | None = None) -> StepPrompts:
    if step not in STEP_VARIABLES:
        raise PromptError(f"unknown step {step!r}")
    layers = [("common", common)]
    if stack is not None:
        layers.append((stack_name or stack.name, stack))
    files: list[tuple[str, str]] = []
    texts: dict[str, str] = {}
    for name in FILES:
        label, path = _pick(step, name, layers)
        data = path.read_bytes()
        files.append((label, hashlib.sha256(data).hexdigest()))
        texts[name] = data.decode("utf-8")
    rules: list[str] = []
    for label, root in layers:
        for path in sorted((root / step / "rules").glob("*.md")):
            data = path.read_bytes()
            files.append((f"{label}/{step}/rules/{path.name}", hashlib.sha256(data).hexdigest()))
            rules.append(data.decode("utf-8").strip())
    try:
        raw = yaml.safe_load(texts["profile.yaml"])
        profile = AgentProfile.model_validate(raw)
    except (yaml.YAMLError, ValueError) as exc:
        raise PromptError(f"{step}: profile.yaml is invalid: {exc}") from exc
    template_text = texts["task.md"].removesuffix("\n")
    task = string.Template(template_text)
    if not task.is_valid():
        raise PromptError(f"{step}: task.md has a malformed placeholder (write $$ for a literal $)")
    unknown = sorted(set(task.get_identifiers()) - STEP_VARIABLES[step])
    if unknown:
        allowed = ", ".join(sorted(STEP_VARIABLES[step]))
        raise PromptError(f"{step}: task.md uses unknown placeholder(s) {', '.join(unknown)} (allowed: {allowed})")
    system = "\n\n".join([texts["system.md"].strip(), *rules]) + "\n"
    return StepPrompts(
        step=step, profile=profile.model_copy(update={"system": system}), system=system, task=task, files=tuple(files)
    )


def check_all(common: Path, stack: Path | None, *, stack_name: str | None = None) -> None:
    """Load every step: raises `PromptError` for the first broken one."""
    for step in STEPS:
        load_step(step, common, stack, stack_name=stack_name)
