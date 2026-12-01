"""Agent tools with the stage policy checked before every action (architecture §4, design decision M4-2/3).

The SDK's file editor, glob and grep tools keep their behaviour; their executor is wrapped so a denied action never
reaches it. `run_command` is our own: argv only, no shell, allowlisted prefixes, the scrubbed build environment.
`ask_human` records one question for a person (the pipeline asks it and re-runs the stage with the answer).
`submit_review` is the reviewer's only output: its action is the review schema, so the SDK validates the arguments,
and the executor checks the criteria ids against the plan before writing the review outside the repository.
Tools are registered once, at import; each conversation passes its policy as JSON-serialisable tool params.
"""

import itertools
import json
import os
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self

from openhands.sdk import Tool
from openhands.sdk.tool import Action, Observation, ToolDefinition, ToolExecutor, register_tool
from openhands.tools.file_editor import FileEditorAction, FileEditorObservation, FileEditorTool
from openhands.tools.glob import GlobAction, GlobObservation, GlobTool
from openhands.tools.grep import GrepAction, GrepObservation, GrepTool
from pydantic import Field

from sdlc_worker.agents.policy import CommandPolicy, PathPolicy
from sdlc_worker.agents.review import CriterionVerdict, ReviewDoc, ReviewFinding
from sdlc_worker.gates.process import run_command

if TYPE_CHECKING:
    from openhands.sdk.conversation import LocalConversation
    from openhands.sdk.conversation.state import ConversationState

TAIL_LINES = 200
WRITE_COMMANDS = frozenset({"create", "str_replace", "insert", "undo_edit"})
REGISTRY_NAMES = {
    "file_editor": "sdlc_file_editor",
    "glob": "sdlc_glob",
    "grep": "sdlc_grep",
    "run_command": "sdlc_run_command",
    "submit_review": "sdlc_submit_review",
    "ask_human": "sdlc_ask_human",
}
MAX_QUESTION_CHARS = 2000
MAX_QUESTION_OPTIONS = 10
MAX_OPTION_CHARS = 200


def _seconds(value: float) -> str:
    return f"{value:g}s"


class _Guard(ToolExecutor[Any, Any]):
    """Runs `check` first; a reason means the inner executor is never called."""

    def __init__(
        self,
        inner: ToolExecutor[Any, Any],
        check: Callable[[Any], str | None],
        deny: Callable[[Any, str], Observation],
        before: Callable[[Any], None] | None = None,
        anchor: Callable[[Any], Any] | None = None,
    ) -> None:
        self._anchor = anchor
        self._inner = inner
        self._check = check
        self._deny = deny
        self._before = before

    def __call__(self, action: Any, conversation: "LocalConversation | None" = None) -> Any:
        if self._anchor is not None:
            action = self._anchor(action)  # the inner executor sees exactly the path that was checked
        reason = self._check(action)
        if reason is not None:
            return self._deny(action, f"denied: {reason}")
        if self._before is not None:
            self._before(action)
        return self._inner(action, conversation)

    def close(self) -> None:
        self._inner.close()

    def interrupt(self) -> None:
        self._inner.interrupt()


def _guarded[T: ToolDefinition[Any, Any]](
    tools: Sequence[T],
    check: Callable[[Any], str | None],
    deny: Callable[[Any, str], Observation],
    before: Callable[[Any], None] | None = None,
    anchor: Callable[[Any], Any] | None = None,
) -> list[T]:
    guarded: list[T] = []
    for tool in tools:
        if tool.executor is None:
            raise ValueError(f"tool {tool.name} has no executor")
        guarded.append(tool.set_executor(_Guard(tool.executor, check, deny, before, anchor)))
    return guarded


def _anchored(root: str) -> Callable[[Any], Any]:
    """A missing or relative `path` becomes absolute under the repository root (the SDK would resolve it against the
    process working directory)."""

    def anchor(action: Any) -> Any:
        path = action.path
        if not path:
            return action.model_copy(update={"path": root})
        if not os.path.isabs(path):
            return action.model_copy(update={"path": os.path.join(root, path)})
        return action

    return anchor


def _pattern_reason(pattern: str | None) -> str | None:
    """Glob patterns stay relative to the search path: no absolute or home patterns, no `..` segments."""
    if pattern and (pattern.startswith(("/", "~")) or ".." in Path(pattern).parts):
        return f"pattern not allowed: {pattern}"
    return None


def _policy(conv_state: "ConversationState", writable: Sequence[str] = (), protected: Sequence[str] = ()) -> PathPolicy:
    return PathPolicy(Path(conv_state.workspace.working_dir), writable=writable, protected=protected)


class SdlcFileEditorTool(FileEditorTool):
    @classmethod
    def create(  # type: ignore[override]
        cls, conv_state: "ConversationState", *, writable: Sequence[str] = (), protected: Sequence[str] = ()
    ) -> Sequence[FileEditorTool]:
        policy = _policy(conv_state, writable, protected)

        def check(action: FileEditorAction) -> str | None:
            if action.command in WRITE_COMMANDS:
                return policy.check_write(action.path)
            return policy.check_read(action.path)

        def deny(action: FileEditorAction, text: str) -> Observation:
            return FileEditorObservation.from_text(text, is_error=True, command=action.command, path=action.path)

        def make_parents(action: FileEditorAction) -> None:
            """The SDK editor does not create directories; agents without a shell need new packages too.
            Only runs after the write was allowed, so every created directory lies inside the repository."""
            if action.command == "create":
                Path(conv_state.workspace.working_dir, action.path).parent.mkdir(parents=True, exist_ok=True)

        root = conv_state.workspace.working_dir
        return _guarded(FileEditorTool.create(conv_state), check, deny, make_parents, _anchored(root))


class SdlcGlobTool(GlobTool):
    @classmethod
    def create(cls, conv_state: "ConversationState") -> Sequence[GlobTool]:  # type: ignore[override]
        policy = _policy(conv_state)
        root = conv_state.workspace.working_dir

        def deny(action: GlobAction, text: str) -> Observation:
            search = action.path or root
            return GlobObservation.from_text(text, is_error=True, files=[], pattern=action.pattern, search_path=search)

        def check(action: GlobAction) -> str | None:
            return _pattern_reason(action.pattern) or policy.check_read(action.path or root)

        return _guarded(GlobTool.create(conv_state), check, deny, anchor=_anchored(root))


class SdlcGrepTool(GrepTool):
    @classmethod
    def create(cls, conv_state: "ConversationState") -> Sequence[GrepTool]:  # type: ignore[override]
        policy = _policy(conv_state)
        root = conv_state.workspace.working_dir

        def deny(action: GrepAction, text: str) -> Observation:
            search = action.path or root
            return GrepObservation.from_text(
                text, is_error=True, matches=[], pattern=action.pattern, search_path=search
            )

        def check(action: GrepAction) -> str | None:
            return _pattern_reason(action.include) or policy.check_read(action.path or root)

        return _guarded(GrepTool.create(conv_state), check, deny, anchor=_anchored(root))


class RunCommandAction(Action):
    argv: list[str] = Field(
        min_length=1,
        description='The command as a list of arguments, e.g. ["./gradlew", "test"]. No shell: no pipes, redirects '
        "or `&&`.",
    )
    timeout_s: float | None = Field(default=None, gt=0, description="Optional time limit in seconds.")


class RunCommandObservation(Observation):
    pass


RUN_COMMAND_DESCRIPTION = """Run one command in the repository root and return its exit code and the last 200 lines
of output. Only the build tool and read-only git commands are allowed; anything else is denied. There is no shell:
pass the program and its arguments as a list."""


class _RunCommandExecutor(ToolExecutor[RunCommandAction, RunCommandObservation]):
    def __init__(
        self,
        *,
        cwd: Path,
        policy: CommandPolicy,
        env: Mapping[str, str],
        timeout_s: float,
        log_dir: Path,
        log_prefix: str,
    ) -> None:
        self._cwd = cwd
        self._policy = policy
        self._env = dict(env)
        self._timeout_s = timeout_s
        self._log_dir = log_dir
        self._log_prefix = log_prefix
        self._count = itertools.count(1)

    def __call__(
        self, action: RunCommandAction, conversation: "LocalConversation | None" = None
    ) -> RunCommandObservation:
        reason = self._policy.check(action.argv)
        if reason is not None:
            return RunCommandObservation.from_text(f"denied: {reason}", is_error=True)
        timeout = min(action.timeout_s or self._timeout_s, self._timeout_s)
        log_path = self._log_dir / f"{self._log_prefix}-{next(self._count)}.log"
        try:
            result = run_command(
                action.argv, cwd=self._cwd, env=self._env, timeout_s=timeout, log_path=log_path, tail_lines=TAIL_LINES
            )
        except OSError as exc:
            return RunCommandObservation.from_text(f"cannot run {action.argv[0]}: {exc.strerror or exc}", is_error=True)
        if result.timed_out:
            return RunCommandObservation.from_text(f"timed out after {_seconds(timeout)}", is_error=True)
        return RunCommandObservation.from_text(f"exit code: {result.exit_code}\n{result.output_tail}")


class RunCommandTool(ToolDefinition[RunCommandAction, RunCommandObservation]):
    @classmethod
    def create(
        cls,
        conv_state: "ConversationState",
        *,
        prefixes: Sequence[Sequence[str]] = (),
        env: Mapping[str, str] | None = None,
        timeout_s: float = 1800,
        log_dir: str = "",
        log_prefix: str = "agent",
    ) -> Sequence[Self]:
        executor = _RunCommandExecutor(
            cwd=Path(conv_state.workspace.working_dir),
            policy=CommandPolicy(prefixes),
            env=env or {},
            timeout_s=timeout_s,
            log_dir=Path(log_dir),
            log_prefix=log_prefix,
        )
        return [
            cls(
                action_type=RunCommandAction,
                observation_type=RunCommandObservation,
                description=RUN_COMMAND_DESCRIPTION,
                executor=executor,
            )
        ]


class SubmitReviewAction(Action):
    summary: str = Field(min_length=1, max_length=2000, description="Two or three sentences on the change as a whole.")
    criteria: list[CriterionVerdict] = Field(
        default_factory=list, description="One verdict per acceptance criterion id listed in the task, no others."
    )
    findings: list[ReviewFinding] = Field(
        default_factory=list, description="Problems found. `blocking` sends the change back to the implementer."
    )


class SubmitReviewObservation(Observation):
    pass


SUBMIT_REVIEW_DESCRIPTION = """Submit your review. Call it exactly once, when you have read enough, then call finish.
Give one verdict per acceptance criterion (met or not_met, with evidence such as a test name or file:line) and list
your findings: `blocking` for correctness bugs, security problems, unmet criteria, tests that cannot fail, or changes
outside the request; `suggestion` for everything else."""


class SubmitReviewExecutor(ToolExecutor[SubmitReviewAction, SubmitReviewObservation]):
    def __init__(self, *, output_path: Path, criteria_ids: Sequence[str]) -> None:
        self._output_path = output_path
        self._criteria_ids = list(criteria_ids)

    def __call__(
        self, action: SubmitReviewAction, conversation: "LocalConversation | None" = None
    ) -> SubmitReviewObservation:
        try:
            doc = ReviewDoc(summary=action.summary, criteria=action.criteria, findings=action.findings)
        except ValueError as exc:
            return SubmitReviewObservation.from_text(f"invalid review: {exc}", is_error=True)
        given = {c.id for c in doc.criteria}
        expected = set(self._criteria_ids)
        if given != expected:
            missing = ", ".join(sorted(expected - given)) or "none"
            unknown = ", ".join(sorted(given - expected)) or "none"
            wanted = ", ".join(self._criteria_ids) or "(none)"
            text = f"criteria must be exactly: {wanted} (missing: {missing}; unknown: {unknown})"
            return SubmitReviewObservation.from_text(text, is_error=True)
        self._output_path.parent.mkdir(parents=True, exist_ok=True)
        self._output_path.write_text(doc.model_dump_json())
        return SubmitReviewObservation.from_text("review recorded; call finish")


class SubmitReviewTool(ToolDefinition[SubmitReviewAction, SubmitReviewObservation]):
    @classmethod
    def create(
        cls, conv_state: "ConversationState", *, output_path: str = "", criteria_ids: Sequence[str] = ()
    ) -> Sequence[Self]:
        if not output_path:
            raise ValueError("submit_review needs an output path")
        executor = SubmitReviewExecutor(output_path=Path(output_path), criteria_ids=criteria_ids)
        return [
            cls(
                action_type=SubmitReviewAction,
                observation_type=SubmitReviewObservation,
                description=SUBMIT_REVIEW_DESCRIPTION,
                executor=executor,
            )
        ]


class AskHumanAction(Action):
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS, description="One precise question.")
    options: list[str] = Field(
        default_factory=list,
        max_length=MAX_QUESTION_OPTIONS,
        description="The answers you see (short), if any; the human may also answer freely.",
    )


class AskHumanObservation(Observation):
    pass


ASK_HUMAN_DESCRIPTION = """Ask a human one question when the request is ambiguous in a way that changes the result.
Call it at most once, before changing files, then call finish: the stage runs again with the answer as feedback."""


class AskHumanExecutor(ToolExecutor[AskHumanAction, AskHumanObservation]):
    def __init__(self, *, output_path: Path) -> None:
        self._output_path = output_path

    def __call__(self, action: AskHumanAction, conversation: "LocalConversation | None" = None) -> AskHumanObservation:
        question = (action.question or "").strip()
        options = [str(o).strip() for o in (action.options or [])]
        problem = None
        if not question or len(question) > MAX_QUESTION_CHARS:
            problem = f"the question must have 1 to {MAX_QUESTION_CHARS} characters"
        elif len(options) > MAX_QUESTION_OPTIONS:
            problem = f"at most {MAX_QUESTION_OPTIONS} options"
        elif any(not o or len(o) > MAX_OPTION_CHARS for o in options):
            problem = f"each option must have 1 to {MAX_OPTION_CHARS} characters"
        if problem is not None:
            return AskHumanObservation.from_text(f"invalid question: {problem}", is_error=True)
        self._output_path.parent.mkdir(parents=True, exist_ok=True)
        self._output_path.write_text(json.dumps({"question": question, "options": options}))
        return AskHumanObservation.from_text("question recorded; call finish")


class AskHumanTool(ToolDefinition[AskHumanAction, AskHumanObservation]):
    @classmethod
    def create(cls, conv_state: "ConversationState", *, output_path: str = "") -> Sequence[Self]:
        if not output_path:
            raise ValueError("ask_human needs an output path")
        return [
            cls(
                action_type=AskHumanAction,
                observation_type=AskHumanObservation,
                description=ASK_HUMAN_DESCRIPTION,
                executor=AskHumanExecutor(output_path=Path(output_path)),
            )
        ]


register_tool(REGISTRY_NAMES["file_editor"], SdlcFileEditorTool)
register_tool(REGISTRY_NAMES["glob"], SdlcGlobTool)
register_tool(REGISTRY_NAMES["grep"], SdlcGrepTool)
register_tool(REGISTRY_NAMES["run_command"], RunCommandTool)
register_tool(REGISTRY_NAMES["submit_review"], SubmitReviewTool)
register_tool(REGISTRY_NAMES["ask_human"], AskHumanTool)


def tool_specs(
    tools: Sequence[str],
    *,
    writable: Sequence[str],
    protected: Sequence[str],
    prefixes: Sequence[Sequence[str]],
    env: Mapping[str, str],
    timeout_s: float,
    log_dir: Path,
    log_prefix: str,
    review_output: Path | None = None,
    criteria_ids: Sequence[str] = (),
    question_output: Path | None = None,
) -> list[Tool]:
    """Profile tool names to SDK tool specs, each carrying the stage's policy."""
    params: dict[str, dict[str, Any]] = {
        "file_editor": {"writable": list(writable), "protected": list(protected)},
        "glob": {},
        "grep": {},
        "run_command": {
            "prefixes": [list(p) for p in prefixes],
            "env": dict(env),
            "timeout_s": timeout_s,
            "log_dir": str(log_dir),
            "log_prefix": log_prefix,
        },
        "submit_review": {"output_path": str(review_output or ""), "criteria_ids": list(criteria_ids)},
        "ask_human": {"output_path": str(question_output or "")},
    }
    unknown = [t for t in tools if t not in REGISTRY_NAMES]
    if unknown:
        raise ValueError(f"unknown agent tools: {unknown}")
    if "submit_review" in tools and review_output is None:
        raise ValueError("submit_review needs review_output")
    if "ask_human" in tools and question_output is None:
        raise ValueError("ask_human needs question_output")
    return [Tool(name=REGISTRY_NAMES[t], params=params[t]) for t in tools]
