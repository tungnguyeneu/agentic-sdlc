"""Plan schema gate (architecture §3, stage 1): plain code on `.sdlc/plan.json`, an untrusted file the agent wrote."""

import json
import os
from pathlib import Path

from pydantic import ValidationError

from sdlc_contract.plan import PlanDoc
from sdlc_contract.states import Stage
from sdlc_worker.gates.base import GateResult

PLAN_PATH = ".sdlc/plan.json"
MAX_PLAN_BYTES = 256 * 1024
MAX_LISTED_ERRORS = 20


def plan_protected(stage: Stage) -> tuple[str, ...]:
    """Only the Plan stage writes the plan: the review judges its acceptance criteria, so later stages may not edit
    them (core rule for every stack; enforced by the tools and the diff gate)."""
    return () if stage is Stage.PLAN else (PLAN_PATH,)


def _fail(summary: str, details: str = "") -> tuple[GateResult, None]:
    body = f"{summary}\n" + (f"\n{details}" if details else "")
    return GateResult(gate="plan", passed=False, summary=summary, feedback_md=f"## Plan\n\n{body}"), None


def _load(root: Path) -> tuple[bytes | None, str | None]:
    """The file's bytes, or a reason it may not be read. Never follows a link out of the repository."""
    path = root / PLAN_PATH
    if os.path.islink(path):
        return None, f"plan: {PLAN_PATH} is a symlink"
    if not os.path.realpath(path).startswith(os.path.realpath(root) + os.sep):
        return None, f"plan: {PLAN_PATH} resolves outside the repository"
    if not path.is_file():
        return None, f"plan: {PLAN_PATH} missing"
    size = path.stat().st_size
    if size > MAX_PLAN_BYTES:
        return None, f"plan: too large ({size} bytes > {MAX_PLAN_BYTES})"
    return path.read_bytes(), None


def check_plan(root: Path) -> tuple[GateResult, PlanDoc | None]:
    data, reason = _load(root)
    if data is None:
        return _fail(reason or "plan: unreadable")
    try:
        raw = json.loads(data.decode("utf-8"))
    except UnicodeDecodeError:
        return _fail("plan: not UTF-8")
    except RecursionError:
        return _fail("plan: JSON nested too deeply")
    except ValueError as exc:
        return _fail(f"plan: not valid JSON: {exc}")
    try:
        doc = PlanDoc.model_validate(raw)
    except ValidationError as exc:
        errors = exc.errors()
        lines = [f"- {'.'.join(str(p) for p in e['loc']) or '(root)'}: {e['msg']}" for e in errors[:MAX_LISTED_ERRORS]]
        return _fail(f"plan: {len(errors)} validation error(s)", "\n".join(lines) + "\n")
    summary = f"plan: {len(doc.tasks)} task(s), {len(doc.acceptance_criteria)} acceptance criteria"
    return GateResult(gate="plan", passed=True, summary=summary), doc
