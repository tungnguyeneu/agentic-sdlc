"""`AgentRunner` on the OpenHands SDK: one `Conversation` per stage attempt in the run's clone (architecture §4)."""

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from openhands.sdk import Agent, LocalConversation
from openhands.sdk.context import AgentContext
from openhands.sdk.conversation import ConversationExecutionStatus
from openhands.sdk.event import ActionEvent, Event
from openhands.sdk.event.conversation_error import ConversationErrorEvent
from openhands.sdk.llm import LLM
from openhands.sdk.tool.builtins import FinishAction
from pydantic import SecretStr

from app.agents.base import AgentEvent, AgentResult, AgentStatus, AgentUsage
from app.agents.events import Redactor, to_agent_event
from app.agents.openhands.tools import tool_specs
from app.agents.profiles import AgentProfile

MAX_ITERATIONS_CODE = "MaxIterationsReached"


def _error(exc: BaseException) -> str:
    root = exc.__cause__ or exc
    return f"{type(root).__name__}: {root}"


class OpenHandsRunner:
    def __init__(
        self,
        *,
        llm_model: str,
        api_key: SecretStr,
        base_url: str | None,
        command_env: Mapping[str, str],
        command_timeout_s: float,
        state_dir: Path,
        log_prefix: str,
        input_cost_per_mtok: float | None = None,  # USD per million tokens; None: LiteLLM's price list
        output_cost_per_mtok: float | None = None,
        llm: LLM | None = None,  # test seam: a scripted TestLLM
    ) -> None:
        self._input_cost = None if input_cost_per_mtok is None else input_cost_per_mtok / 1_000_000
        self._output_cost = None if output_cost_per_mtok is None else output_cost_per_mtok / 1_000_000
        self._llm_model = llm_model
        self._api_key = api_key
        self._base_url = base_url
        self._command_env = dict(command_env)
        self._command_timeout_s = command_timeout_s
        self._state_dir = state_dir
        self._log_prefix = log_prefix
        self._llm = llm

    def _make_llm(self, profile: AgentProfile) -> LLM:
        if self._llm is not None:
            return self._llm
        return LLM(
            model=profile.model or self._llm_model,
            api_key=self._api_key,
            base_url=self._base_url,
            usage_id=f"sdlc-{profile.role}",
            input_cost_per_token=self._input_cost,
            output_cost_per_token=self._output_cost,
        )

    def run(
        self,
        profile: AgentProfile,
        prompt: str,
        workdir: Path,
        on_event: Callable[[AgentEvent], None],
        session_id: str | None = None,
    ) -> AgentResult:
        redact = Redactor([self._api_key.get_secret_value()])
        final: list[str] = []
        errors: list[str] = []
        max_iterations = False

        def callback(event: Event) -> None:
            nonlocal max_iterations
            if isinstance(event, ActionEvent) and isinstance(event.action, FinishAction):
                final.append(redact(event.action.message))
            if isinstance(event, ConversationErrorEvent) and event.code == MAX_ITERATIONS_CODE:
                max_iterations = True
            mapped = to_agent_event(event, redact)
            if mapped is not None:
                if mapped.kind == "error":
                    errors.append(mapped.text)
                on_event(mapped)

        specs = tool_specs(
            profile.tools,
            writable=profile.writable,
            protected=profile.protected,
            prefixes=profile.commands,
            env=self._command_env,
            timeout_s=self._command_timeout_s,
            log_dir=self._state_dir / "logs",
            log_prefix=f"agent-{self._log_prefix}",
            review_output=Path(profile.review_output) if profile.review_output else None,
            criteria_ids=profile.criteria_ids,
            question_output=Path(profile.question_output) if profile.question_output else None,
        )
        context = AgentContext(
            load_user_skills=False,
            load_public_skills=False,
            load_project_skills=False,
            load_memory=False,
            system_message_suffix=profile.system_text(),
        )
        agent = Agent(llm=self._make_llm(profile), tools=specs, agent_context=context)
        conversation = LocalConversation(
            agent=agent,
            workspace=str(workdir.resolve()),
            # Not persisted: the SDK's event store is not redacted, and each attempt starts a fresh conversation.
            persistence_dir=None,
            callbacks=[callback],
            max_iteration_per_run=profile.max_iterations,
            visualizer=None,
        )
        error: str | None = None
        try:
            # The SDK's @observe decorator erases these signatures (mypy's verdict even depends on its cache state),
            # so they are called through an untyped reference.
            untyped: Any = conversation
            untyped.send_message(prompt)
            untyped.run()
        except Exception as exc:
            error = redact(_error(exc))
        status = self._status(conversation.state.execution_status, error, max_iterations)
        if status == "error" and error is None and errors:
            error = errors[-1]  # the SDK caught it (e.g. an authentication error) and only reported an event
        metrics = conversation.conversation_stats.get_combined_metrics()
        tokens = metrics.accumulated_token_usage
        usage = AgentUsage(
            input_tokens=tokens.prompt_tokens if tokens else 0,
            output_tokens=tokens.completion_tokens if tokens else 0,
            cost_usd=metrics.accumulated_cost,
        )
        conversation.close()
        return AgentResult(status=status, final_message=final[-1] if final else "", usage=usage, error=error)

    @staticmethod
    def _status(state: ConversationExecutionStatus, error: str | None, max_iterations: bool) -> AgentStatus:
        if error is not None:
            return "error"
        if state is ConversationExecutionStatus.FINISHED:
            return "finished"
        if max_iterations:
            return "max_iterations"
        if state is ConversationExecutionStatus.STUCK:
            return "stuck"
        return "error"
