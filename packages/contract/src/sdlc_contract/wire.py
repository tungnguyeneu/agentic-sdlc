"""The JSON wire format between the worker and the control plane's internal API (M8 design decision 2).

Pure: shared by `HttpControlPlaneClient` (worker) and `sdlc_control_plane/api/routes/internal.py` (control plane).
"""

from dataclasses import asdict
from typing import Any

from sdlc_contract.client import JobSpec, StageReport
from sdlc_contract.human import (
    Decision,
    HumanDecision,
    HumanReply,
    HumanRequest,
    InlineComment,
    RequestKind,
    RequestStatus,
)
from sdlc_contract.mailbox import MailMessage, MessageType
from sdlc_contract.states import Stage

Json = dict[str, Any]


def job_to_json(job: JobSpec) -> Json:
    data = asdict(job)
    data["entry_stage"] = job.entry_stage.value
    data["config"] = dict(job.config)
    return data


def job_from_json(data: Json) -> JobSpec:
    return JobSpec(**{**data, "entry_stage": Stage(data["entry_stage"]), "config": dict(data["config"])})


def mail_to_json(mail: MailMessage) -> Json:
    return {"id": mail.id, "type": mail.type.value, "body": mail.body, "sender": mail.sender}


def mail_from_json(data: Json) -> MailMessage:
    return MailMessage(
        id=int(data["id"]), type=MessageType(data["type"]), body=str(data["body"]), sender=str(data["sender"])
    )


def report_to_json(report: StageReport) -> Json:
    return {**asdict(report), "stage": report.stage.value}


def report_from_json(data: Json) -> StageReport:
    return StageReport(
        stage=Stage(data["stage"]),
        passed=bool(data["passed"]),
        summary=data.get("summary"),
        checkpoint_sha=data.get("checkpoint_sha"),
        input_tokens=data.get("input_tokens"),
        output_tokens=data.get("output_tokens"),
        cost_usd=data.get("cost_usd"),
    )


def request_to_json(request: HumanRequest) -> Json:
    return {
        "kind": request.kind.value,
        "stage": request.stage.value,
        "summary": request.summary,
        "options": [o.value for o in request.options],
        "artifacts": [[name, version] for name, version in request.artifacts],
        "checkpoint_sha": request.checkpoint_sha,
        "suggested_reentry": request.suggested_reentry.value if request.suggested_reentry else None,
        "question": request.question,
        "choices": list(request.choices),
    }


def request_from_json(data: Json) -> HumanRequest:
    reentry = data.get("suggested_reentry")
    return HumanRequest(
        kind=RequestKind(data["kind"]),
        stage=Stage(data["stage"]),
        summary=str(data["summary"]),
        options=tuple(Decision(o) for o in data["options"]),
        artifacts=tuple((str(n), int(v)) for n, v in data.get("artifacts", [])),
        checkpoint_sha=data.get("checkpoint_sha"),
        suggested_reentry=Stage(reentry) if reentry else None,
        question=data.get("question"),
        choices=tuple(str(c) for c in data.get("choices", [])),
    )


def _decision_to_json(d: HumanDecision) -> Json:
    return {
        "decision": d.decision.value,
        "comment": d.comment,
        "reentry_stage": d.reentry_stage.value if d.reentry_stage else None,
        "inline_comments": [asdict(c) for c in d.inline_comments],
        "plan": dict(d.plan) if d.plan is not None else None,
        "answer": d.answer,
        "actor": d.actor,
    }


def _decision_from_json(data: Json) -> HumanDecision:
    reentry = data.get("reentry_stage")
    return HumanDecision(
        decision=Decision(data["decision"]),
        comment=str(data.get("comment", "")),
        reentry_stage=Stage(reentry) if reentry else None,
        inline_comments=tuple(InlineComment(**c) for c in data.get("inline_comments", [])),
        plan=data.get("plan"),
        answer=data.get("answer"),
        actor=str(data.get("actor", "")),
    )


def reply_to_json(reply: HumanReply) -> Json:
    return {
        "status": reply.status.value,
        "decision": _decision_to_json(reply.decision) if reply.decision is not None else None,
    }


def reply_from_json(data: Json) -> HumanReply:
    decision = data.get("decision")
    return HumanReply(RequestStatus(data["status"]), _decision_from_json(decision) if decision else None)
