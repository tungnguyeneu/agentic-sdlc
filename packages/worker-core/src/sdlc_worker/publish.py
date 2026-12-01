"""Pushing the run branch and the PR text (architecture §3 row 9, §11, §12.2; CLAUDE.md rule 7).

Worker code owns pushes: squash the commits since the last push, run the pre-push gate (diff gate and secret scan),
then push with the bot token through GIT_ASKPASS. Never `--force`. The control plane opens the PR (`open_pr`).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from sdlc_contract.client import JobSpec
from sdlc_contract.plan import PlanDoc
from sdlc_contract.secrets import SecretFileError, read_secret_file
from sdlc_contract.states import PIPELINE, Stage
from sdlc_worker.gates.prepush import pre_push_gate
from sdlc_worker.workspace.base import Workspace

MAX_PR_TITLE_CHARS = 72
MAX_PR_BODY_CHARS = 60_000
MAX_REQUEST_CHARS = 10_000
MAX_NOTE_CHARS = 2_000
_TRUNCATED = "\n\n[truncated]\n"


@dataclass(frozen=True)
class Publisher:
    """How the worker pushes: the Git user and the file holding its token, plus every secret file whose content must
    never leave in a push (the pre-push gate looks for each value)."""

    username: str | None
    token_file: Path | None
    secret_files: tuple[Path, ...] = ()


class PushRejected(Exception):
    """The pre-push gate failed. The findings name the problem (path, pattern, secret index), never the secret."""

    def __init__(self, findings: tuple[str, ...]) -> None:
        super().__init__("pre-push gate: " + "; ".join(findings))
        self.findings = findings


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - len(_TRUNCATED)] + _TRUNCATED


def pr_title(job: JobSpec, plan: PlanDoc | None) -> str:
    first = next((line.strip() for line in job.request_text.splitlines() if line.strip()), f"Run {job.run_id}")
    title = " ".join((plan.title if plan is not None else first).split())
    return title if len(title) <= MAX_PR_TITLE_CHARS else title[: MAX_PR_TITLE_CHARS - 1] + "…"


def pr_text(
    job: JobSpec,
    plan: PlanDoc | None,
    summaries: Mapping[Stage, str],
    flagged: Sequence[str],
    build_files: Sequence[str] = (),
    notes: Sequence[str] = (),
) -> tuple[str, str]:
    """The PR title and body (a code template in V1; the PR-writer agent comes later). `notes` are the human mailbox
    messages this job applied, one list item each (flattened to one line, so they cannot add headings)."""
    criteria = "\n".join(f"- {c.id}: {c.text}" for c in plan.acceptance_criteria) if plan is not None else "(no plan)"
    gates = "\n".join(
        f"- {stage.value}: {summaries[stage]}" for stage in PIPELINE if stage in summaries and stage is not Stage.REVIEW
    )
    hotspots = [name for name in flagged if name.startswith("sonar-hotspots-")]
    sections = [
        ("Request", _cut(job.request_text.strip(), MAX_REQUEST_CHARS)),
        ("Acceptance criteria", criteria),
        ("Quality gates", gates or "(none ran)"),
        ("Review summary", summaries.get(Stage.REVIEW) or "(no review)"),
        ("Build files changed", "\n".join(f"- {p}" for p in build_files) or "none"),
        (
            "Security hotspots",
            "\n".join(f"- see run artifact `{n}`" for n in hotspots) or "none flagged",
        ),
    ]
    if notes:
        items = "\n".join("- " + _cut(" ".join(note.split()), MAX_NOTE_CHARS) for note in notes)
        sections.append(("Notes from humans", items))
    body = "\n\n".join(f"## {title}\n\n{text}" for title, text in sections)
    body += f"\n\n---\nagentic-sdlc run {job.run_id}, branch `{job.run_branch}`\n"
    return pr_title(job, plan), _cut(body, MAX_PR_BODY_CHARS)


def _secret_values(files: Sequence[Path]) -> list[str]:
    values = []
    for path in files:
        try:
            values.append(read_secret_file(path).get_secret_value())
        except SecretFileError:
            continue  # not configured on this machine: nothing to look for
    return values


def publish(
    ws: Workspace,
    job: JobSpec,
    publisher: Publisher,
    *,
    onto: str,
    base_sha: str,
    message: str,
    allowed: Sequence[str],
    protected: Sequence[str],
    ignorable: Sequence[str],
) -> str:
    """Squash the commits after `onto` into one, check everything since `base_sha`, push; returns the pushed SHA."""
    sha = ws.squash(onto, message)
    gate = pre_push_gate(
        ws,
        base_sha,
        allowed=allowed,
        protected=protected,
        secret_values=_secret_values(publisher.secret_files),
        ignorable=ignorable,
    )
    if not gate.passed:
        raise PushRejected(gate.findings)
    ws.push(job.repository_url, job.run_branch, username=publisher.username, token_file=publisher.token_file)
    return sha
