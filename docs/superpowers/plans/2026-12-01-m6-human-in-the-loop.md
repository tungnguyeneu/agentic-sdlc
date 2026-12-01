# M6 — Human in the Loop Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A run waits for a human at the plan, optionally after the tests, on agent questions, on escalations and
before the push. A change request re-runs the pipeline from the stage the human picks. After the pre-PR approval,
worker code squashes, checks and pushes `agent/wi-<n>`, and the control plane opens the PR on Gitea.

**Architecture:**
- **One request mechanism for every human wait.** It is an `approval_request` row on the control plane, plus
  `wait_for_human()` on the worker:
  - the worker creates the request and the run moves to `AWAITING_APPROVAL`, `AWAITING_INPUT` or `ESCALATED`;
  - the worker long-polls for the reply and heartbeats while it waits (V1 is pause-and-wait, architecture §11);
  - the human decides through the public API;
  - a sweep parks the run when the request expires.
- **The pipeline loop stays deterministic code.** The human's decision only chooses between options the worker
  offered: approve, request changes (with a re-entry stage), retry with a hint, fix by hand, answer, abort.
- **Worker code owns pushes** (CLAUDE.md rule 7):
  - squash the commits since the last push;
  - run the pre-push gate (diff gate and built-in secret scan);
  - push with the bot token through `GIT_ASKPASS`.

  The control plane creates or updates the PR with its own API token (`ScmClient`, Gitea).

**Tech Stack:**
- Python 3.12, FastAPI, SQLAlchemy 2 and Alembic, httpx (all already dependencies).
- Gitea `1.27.3` (dev Compose, `http://localhost:3000`).
- No new dependency: the secret scanner is our own `app/gates/secrets.py`, the user's choice for M6.

**Spec:** `docs/roadmap.md` (M6), `docs/architecture.md` §3, §6, §8, §9, §10, §11, §12.2, §13, §17, `CLAUDE.md`.
User decisions (2026-11-30/12-01):
- setting up Gitea is approved;
- the secret scanner is built-in;
- the human-driven acceptance run is done later by the user, so M6 is proven by automated tests, including one
  against the real Gitea.

## Global Constraints

- **The worker never touches the database** (CLAUDE.md rule 1; `tests/test_architecture.py`).
  - Shared enums and dataclasses go in `app/core/human.py`: pure definitions, no SQLAlchemy.
  - Control-plane logic goes in `app/core/approvals.py`.
  - The worker reaches it only through `ControlPlaneClient`.
- **Orchestration is deterministic** (rule 2). Decisions are validated against the options the request carries,
  both by the API (422) and again by the worker.
- **All human waits go through `wait_for_human()`** (rule 5).
- **Secrets are files** (rule 4):
  - `SDLC_GIT_TOKEN_FILE` holds the bot's push token, used by the worker;
  - `SDLC_GIT_API_TOKEN_FILE` holds the PR token, used by the control plane only;
  - `SDLC_GIT_API_TOKEN` (a `SecretStr` from `.env`) is removed.

  Tokens never appear in argv, env vars, git config, remote URLs, logs, artifacts, prompts or exception messages.
- **Git run by worker code** uses `-c core.hooksPath=/dev/null` (existing `gitcmd.git`).
  - No force push, ever.
  - The pre-push gate runs before every push (rule 7).
- **The control plane binds to `127.0.0.1` only.**
  - Artifact content is served as `text/plain; charset=utf-8` with `X-Content-Type-Options: nosniff`.
  - Artifact files are read only from inside the artifact directory.
- **Default tests stay offline.**
  - Gitea tests use `httpx.MockTransport` or a `file://` remote.
  - Real-Gitea tests carry `@pytest.mark.gitea` and are opt-in with `SDLC_GITEA_TESTS=1`.
- **Without a human loop, behaviour is unchanged.** `run_worker(..., human=None)` behaves as before M6: no approvals,
  and an escalation ends the worker. Existing worker tests stay green unchanged, except where a task says otherwise.
- `mypy --strict`, ruff clean, line length 120.
- Branch `m6-human-in-the-loop`. Commit only; never push to GitHub.

## Design decisions this plan makes

1. **Request kinds and run states** (`app/core/human.py`):

   | `RequestKind` | Run state while waiting | Options the worker offers |
   |---|---|---|
   | `plan` | `AWAITING_APPROVAL` | `approve`, `edit`, `request_changes`, `reject` |
   | `tests` | `AWAITING_APPROVAL` | `approve`, `request_changes` |
   | `pre_pr` | `AWAITING_APPROVAL` | `approve`, `request_changes`, `abort` |
   | `question` | `AWAITING_INPUT` | `answer`, `abort` |
   | `escalation` | `ESCALATED` | `retry`, `fix_by_hand` (only when the worker can push), `abort` |
   | `manual_fix` | `ESCALATED` | `resume`, `abort` |

   - `request_changes` is offered only while that kind's change rounds are below `retry_caps.change_rounds`
     (new, default 3, architecture §6 "cap on change rounds per gate").
   - `reject` and `abort` end the run. The control plane moves it to `CANCELLED` when it records the decision; the
     worker sees the decision and returns `CANCELLED` without calling `finish_run`.
   - Every other decision moves the run back to `RUNNING`.
2. **Which approvals a run asks for** come from `required_approvals(autonomy, approve_tests)`:
   - `supervised` → `{plan, tests, pre_pr}`;
   - `standard` → `{plan, pre_pr}`;
   - `autonomous` → `{}`;
   - plus `tests` whenever `optional_gates.approve_tests` (new, default false) is set.

   Autonomy comes from `repository.autonomy_level`, carried in the new field `JobSpec.autonomy`. Questions and
   escalations are always asked.
3. **Re-entry stages.** `allowed_reentry(kind, stage)` returns:
   - for `request_changes`: the stages among (`plan`, `tests`, `implement`) up to and including the request's stage
     (§6 table);
   - for `retry` and `resume`: every pipeline stage up to and including the request's stage, except `pr`.

   The suggested default is the request's own stage for plan and tests; `implement` for pre-PR; the retry target of
   the failed stage for escalations (`RETRY_TARGET`). For a triage escalation it is: `test_bug` → `tests`,
   `spec_ambiguity` → `plan`, `env_issue` → `build`.
4. **Change requests.**
   - The worker renders the decision as Markdown:
     - `## Change request (round N)`, then the comment;
     - `### Inline comments`, then lines `- path:line: text` or `- AC-1: text`.
   - It stores that as `change-request-<n>.md`. The text is the feedback of the re-entry stage, so it lands in the
     prompt of the agent at that stage.
   - The workspace resets to the checkpoint before the re-entry stage. Every later stage re-runs, gates included.
   - An earlier approval stays valid when its content is unchanged: the worker keeps the sha256 of what each kind
     approved and skips a request whose content hash was already approved (log line `<kind> approval still valid`).
     Content means:
     - plan: `.sdlc/plan.json` bytes;
     - tests: the tests diff text;
     - pre-PR: the diff patch plus the PR text.
5. **`edit` (plan only)** carries the full edited plan.
   - The API validates it with `PlanDoc` (422 if invalid).
   - The worker writes it to `.sdlc/plan.json` with `json.dumps(plan, indent=2) + "\n"` and checks it with
     `check_plan`.
   - It commits it through the normal checkpoint path, with the PLAN allowlist and the message
     `sdlc: plan edited by <actor> (run N)`.
   - It stores a new `plan.json` version and records the edited hash as approved.
6. **Versioned artifacts.** `put_artifact` returns the new version: `max(version) + 1` per `(run_id, name)`.
   - Version 1 stays at `<artifact_dir>/<run_id>/<name>`, as today. Version N ≥ 2 lives at
     `<artifact_dir>/<run_id>/v<N>/<name>`.
   - The Plan stage now stores `plan.json` (versioned) instead of `plan-<attempt>.json`.
   - New artifacts:
     - `tests.diff`;
     - `diff.patch`, the run base to HEAD, capped at 2,000,000 characters plus a truncation line;
     - `pr.md`, the title then the body;
     - `change-request-<n>.md`.

   A request's payload names its artifacts as `(name, version)`. The decision's audit event records their sha256
   values and the checkpoint SHA: what the human saw (§6).
7. **Expiry and recovery.**
   - Requests expire `SDLC_APPROVAL_EXPIRY_H` hours after creation (default 24). The dispatcher tick calls
     `expire_due`: the request becomes `expired` and the run becomes `PARKED` with the error
     `approval <id> expired`. The waiting worker sees `expired` and returns `PARKED`.
   - `ESCALATED` now always has a live, heartbeating worker (it waits for the human). So:
     - the recovery sweeps treat it like the other waiting states (they mark it `INTERRUPTED` when its worker is
       gone), which supersedes the M3 review decision;
     - the transition `ESCALATED → PARKED` is added.
8. **Pushes.**
   - Worker code pushes `agent/wi-<n>` in two cases only:
     - after the pre-PR approval (or directly in `autonomous` mode);
     - when the human picks `fix_by_hand` on an escalation, so they have a branch to fix.
   - Before each push it squashes the commits since the last push (or since the run base) into one commit. The
     remote history then only grows, and no push needs `--force`.
   - The pre-push gate (`pre_push_gate`) checks the diff from the run base:
     - allowed: the union of the pack's stage allowlists, plus the paths humans changed;
     - protected: `ALWAYS_PROTECTED`, `plan_protected(Stage.PR)` and `pack.protected(Stage.PR)`;
     - secret values: the contents of every configured secret file (LLM key, Sonar token, Git token).
   - A failed gate is a stage error. Its summary lists the findings, never the matched text.
   - The PR contains `.sdlc/plan.json` on purpose: reviewers see the acceptance criteria.
9. **PR text is a code template in M6, not an agent.** The PR-writer agent of §3 row 9 is deferred and recorded in the
   decision log.
   - Title: the plan title, or else the first line of the request; at most 72 characters.
   - Body sections: Request, Acceptance criteria, Quality gates (one line per stage summary), Review summary,
     Build files changed, Security hotspots (names of the flagged artifacts), and a footer with the run id and
     branch.
   - The body is capped at 60,000 characters.
10. **The PR stage is pipeline code, not a handler.** With a `Publisher` configured, the pipeline runs the PR stage
    itself:
    1. render `pr.md` and `diff.patch`;
    2. ask for the pre-PR approval when required;
    3. squash, run the pre-push gate and push;
    4. call `client.open_pr(title, body)`. The control plane records `work_item.pr_id` and `pr_url` and moves the run
       `RUNNING → PR_OPEN`;
    5. call `stage_finished(PR, checkpoint_sha=<pushed sha>)`;
    6. call `finish_run(DONE)`.

    Without a `Publisher`, PR stays the dummy stage. `open_pr` returns `None` (and the run stays `RUNNING`) when no
    API token file is set. The control plane refuses a repository URL outside `SDLC_GIT_BASE_URL`
    (`ScmError("repository is not on the configured Git host")`).
11. **Escalation actions.** Retry caps, the global budget, the token budget and non-`impl_bug` triage now call
    `wait_for_human(escalation)` instead of `finish_run(ESCALATED)` when `human` is set.
    - **`retry`:**
      - the comment and inline comments become a `## Hint from a human` section appended to the re-entry stage's
        feedback;
      - the gate-failure counters, the iteration count and the token count reset to zero;
      - the workspace resets to the checkpoint before the re-entry stage.
    - **`fix_by_hand`:**
      1. squash and push (pre-push gate);
      2. ask `manual_fix`, whose summary names the branch and the pushed SHA;
      3. on `resume`, fetch the branch, require it to descend from the pushed SHA, and fast-forward;
      4. run the human diff gate: allowed `**`, protected as in the pre-push gate, `ignorable` from the pack;
      5. add the changed paths to `human_paths`, which agent stages may no longer write (§6, "human-written tests are
         protected");
      6. continue from the re-entry stage without resetting (the human's commits are the new baseline).
    - **`abort`:** the run ends `CANCELLED`.

    A reset target is never behind the last pushed SHA: if the checkpoint before the re-entry stage is not a
    descendant of it, the workspace resets to the pushed SHA instead.
12. **Questions (`ask_human`).**
    - A tool for the planner, the test writer and the implementer. Its action is
      `{question: 1–2000 chars, options: ≤10 strings of ≤200 chars}`. The executor writes it as JSON to the bound
      `question_output` path (state directory) and answers `question recorded; call finish`.
    - When the file exists after the conversation, the handler returns
      `StageOutcome(report=failed "needs input: <question>", question=AgentQuestion(...))`.
    - The pipeline asks `question` (`AWAITING_INPUT`) and appends `## Answer from a human` (question and answer) to
      that stage's feedback. It resets to the checkpoint and re-runs the same stage; this does not count as a gate
      failure.
    - The cap is 3 questions per stage per run. The fourth question, or any question when `human` is `None`, fails
      the stage (`needs input: <question>`).
13. **Waiting.** `wait_for_human(client, run_id, request, *, poll_s)`:
    1. calls `request_human`;
    2. loops: heartbeat, then `human_reply(run_id, id, wait_s=poll_s)`;
    3. a decided reply returns the `HumanDecision`;
    4. `expired` raises `RunEnded(PARKED)`;
    5. `cancelled`, or a decision in `ENDING`, raises `RunEnded(CANCELLED)`.

    The pipeline catches `RunEnded` and returns its status without calling `finish_run`. The in-process
    `human_reply` polls the database every 0.5 s until `wait_s`. Production `poll_s` is 30.
14. **Public API** (no login in V1; the actor is `settings.local_user`):
    - `GET /api/approvals?status=pending&run_id=` (the inbox);
    - `GET /api/approvals/{id}`;
    - `POST /api/approvals/{id}/decision`: 404 if unknown, 409 if not pending, 422 if the decision, re-entry stage,
      answer or plan is invalid for the request;
    - `GET /api/runs/{id}/artifacts`;
    - `GET /api/runs/{id}/artifacts/{name}?version=`, which defaults to the latest version.

    `RunOut` gains `pr_url` and `pending_approval_id`.
15. **Gitea dev setup is a script.** `dev/gitea_setup.py` is idempotent and can run again.
    - It creates:
      - the admin `sdlc-admin` (`gitea admin user create --random-password`, with the password captured from stdout
        straight into a file);
      - the org `sdlc` and the repository `sdlc/spring-sample`, with `samples/spring-sample` pushed as `main`;
      - the bot `sdlc-bot` with write access;
      - branch protection on `main` (only `sdlc-admin` may push);
      - two `write:repository` tokens.
    - All secrets go to `~/.config/agentic-sdlc/` (mode 0600) and are never printed: `gitea-admin.password`,
      `gitea-bot.token`, `gitea-api.token`.

## Review Focus

1. **A decision arrives that the request did not offer:**
   - `edit` on a pre-PR request, `request_changes` after the round cap, or `reentry_stage=sonar` on a change request;
   - an answer missing for a question;
   - two decisions racing on one request.

   Expected: the API returns 422 or 409, the request stays pending (or only the first decision counts), and the run
   state does not move. Tests: `test_decide_rejects_option_not_offered`,
   `test_decide_twice_conflicts`, `test_decide_validates_reentry_and_plan` (Task 3).
2. **The human-fixed branch on Gitea is hostile or diverged:**
   - force-pushed so it no longer contains the pushed SHA;
   - touching `.gitea/workflows`, `.sdlc/config.yaml` or the Gradle wrapper;
   - adding a symlink to `/etc`.

   Expected: a stage error naming the problem, no fast-forward, and nothing pushed later. Tests:
   `test_resume_rejects_diverged_branch`, `test_resume_rejects_protected_human_change` (Task 9).
3. **Something tries to leak a secret through the push.** The implementer writes the LLM key or the Sonar token into
   a source file, or a test fixture contains `ghp_…`. Expected: the pre-push gate fails with
   `exact secret value <n>` or `pattern: github-token`, never the value. Nothing is pushed, and the run is `FAILED`
   with that summary. Tests: `test_pr_stage_secret_in_diff_blocks_push` (Task 8), plus the existing `test_secrets`.
4. **The run's waiting worker dies, or the request expires.** A control plane restart, a lost heartbeat while
   `ESCALATED`, or an expiry while `AWAITING_INPUT`. Expected: `INTERRUPTED` or `PARKED`, the work item freed, and a
   later `decide` gets 409. Tests: `test_expire_due_parks_run`, `test_escalated_waiting_run_recovered` (Task 2/3),
   `test_wait_for_human_expired_returns_parked` (Task 5).
5. **A change request after a push.** `request_changes` at pre-PR after an earlier `fix_by_hand` push, with re-entry
   `plan`. Expected: the reset target is the pushed SHA (never behind it), the next push is a fast-forward, and no
   `--force` is used. Test: `test_reentry_never_resets_behind_push` (Task 9).

---

### Task 1: Gitea dev setup and Git settings

**Files:**
- Create: `dev/gitea_setup.py`, `tests/dev/test_gitea_setup.py` (+ `tests/dev/__init__.py`)
- Modify: `app/core/settings.py`, `app/agents/secrets.py`, `.env.example`, `docs/dev-setup.md` §4.2 and §4.5,
  `tests/core/test_settings.py`, `tests/agents/test_secrets.py`

**Interfaces:**
- Produces:
  - `Settings` gains:
    - `git_token_file: Path | None = None`;
    - `git_username: str = "sdlc-bot"`;
    - `git_api_token_file: Path | None = None`;
    - `approval_expiry_h: float = Field(24, gt=0)`.
  - `git_api_token` is removed. Blank token-file values are unset (add the new fields to `_blank_is_unset`).
  - `read_secret_file(path: Path | None, label: str = "secret file") -> SecretStr`. The error reads
    `f"{label} missing or empty: {path}"`. The LLM caller passes `"LLM key file"` and Sonar passes
    `"Sonar token file"`.
  - In `dev/gitea_setup.py`:
    - `plan_actions(state: GiteaState) -> list[str]`: the ordered names of the steps still to do, out of
      `admin, org, repo, push_sample, bot, collaborator, protection, bot_token, api_token`;
    - `GiteaState` (a dataclass of booleans read from the API);
    - `main() -> int`.

- [ ] **Step 1: Write the failing tests.**
  - `test_settings_git_files_and_expiry`: blank `SDLC_GIT_TOKEN_FILE` → `None`; the default `approval_expiry_h` is
    24; `Settings` has no attribute `git_api_token`.
  - `test_read_secret_file_label`: the message is `"Sonar token file missing or empty: /x"`.
  - `test_plan_actions_idempotent`:
    - all-false state → the full list in order;
    - all-true → `[]`;
    - the repo exists but is empty → contains `push_sample`;
    - the token files exist → no `bot_token` or `api_token`.
- [ ] **Step 2: Run.** `uv run pytest tests/core/test_settings.py tests/agents/test_secrets.py tests/dev -q`.
  Expected: FAIL, because the attributes and `dev/gitea_setup.py` are missing.
- [ ] **Step 3: Implement.**
  - The settings fields and the label parameter. Update every `read_secret_file` caller.
  - The script uses httpx against `SDLC_GIT_BASE_URL` with basic auth (`sdlc-admin` and the password file) and
    `docker compose -f dev/compose.yaml exec -T -u git gitea gitea admin user …` for the admin user.
  - The sample is pushed from a temp copy via `git -c core.hooksPath=/dev/null push`, with `write_askpass` and the
    API token file.
  - The bot's password is random and used only in memory to create its token.
  - Token files are written with `os.open(..., 0o600)`.
  - Print only paths, URLs and step names.
- [ ] **Step 4: Run Step 2's command.** Expected: PASS.
- [ ] **Step 5: Provision the real Gitea.** `uv run python dev/gitea_setup.py`, run twice. Expected:
  - the first run lists the steps it did, and the second prints `nothing to do`;
  - `ls -l ~/.config/agentic-sdlc/gitea-*` shows `-rw-------`;
  - `git ls-remote http://localhost:3000/sdlc/spring-sample.git main` shows one ref.

  Then add `SDLC_GIT_TOKEN_FILE`, `SDLC_GIT_API_TOKEN_FILE` and `SDLC_GIT_USERNAME=sdlc-bot` to the local `.env`.
  Never print or read the token values.
- [ ] **Step 6: Docs.**
  - `dev-setup.md` §4.2 becomes "run `uv run python dev/gitea_setup.py`", followed by what it creates.
  - §4.5 `.env`: `SDLC_GIT_TOKEN_FILE`, `SDLC_GIT_API_TOKEN_FILE`, `SDLC_APPROVAL_EXPIRY_H`. No token values in
    `.env`.
  - `.env.example` likewise.
- [ ] **Step 7: Run the full suite** (`uv run pytest -q`), then commit:
  `feat: gitea dev setup script and file-based git tokens`.

### Task 2: States, approval table, versioned artifacts

**Files:**
- Create: `app/core/human.py`, `app/db/migrations/versions/0004_approvals.py`
- Modify:
  - `app/core/states.py` (add `ESCALATED → PARKED`);
  - `app/db/models.py` (`ApprovalRequest`, `WorkItem.pr_url`);
  - `app/core/queue.py` (`_RECOVERABLE = sorted(ACTIVE)`);
  - `app/launcher/inprocess_client.py` (`put_artifact` returns a version);
  - `app/worker/client.py` (`put_artifact` returns `int`; `JobSpec.autonomy: str = "supervised"`; `get_job` fills
    it);
  - `app/core/repo_config.py` (`RetryCaps.change_rounds: int = Field(3, ge=0)`, `OptionalGates.approve_tests: bool =
    False`);
  - `tests/worker/fakes.py` (`RecordingClient.put_artifact` returns a per-name counter).
- Test: `tests/core/test_human.py`, `tests/core/test_states.py`, `tests/core/test_queue.py`, `tests/db/test_models.py`,
  `tests/db/test_migrations.py`, `tests/launcher/test_inprocess.py`

**Interfaces:**
- Produces (`app/core/human.py`, with no DB imports):
  - **Enums:**
    - `RequestKind(StrEnum)`: `PLAN="plan"`, `TESTS="tests"`, `PRE_PR="pre_pr"`, `QUESTION="question"`,
      `ESCALATION="escalation"`, `MANUAL_FIX="manual_fix"`;
    - `Decision(StrEnum)`: `approve, edit, request_changes, reject, abort, answer, retry, fix_by_hand, resume`
      (values equal to the names);
    - `RequestStatus(StrEnum)`: `pending, decided, expired, cancelled`.
  - **Constants:** `WAIT_STATUS: Mapping[RequestKind, RunStatus]` (decision 1);
    `ENDING = frozenset({Decision.REJECT, Decision.ABORT})`.
  - **Dataclasses:**
    - `InlineComment(text: str, file: str | None = None, line: int | None = None, criterion: str | None = None)`;
    - `HumanRequest(kind, stage: Stage, summary: str, options: tuple[Decision, ...], artifacts: tuple[tuple[str,
      int], ...] = (), checkpoint_sha: str | None = None, suggested_reentry: Stage | None = None, question: str |
      None = None, choices: tuple[str, ...] = ())`;
    - `HumanDecision(decision: Decision, comment: str = "", reentry_stage: Stage | None = None, inline_comments:
      tuple[InlineComment, ...] = (), plan: Mapping[str, Any] | None = None, answer: str | None = None, actor: str =
      "")`;
    - `HumanReply(status: RequestStatus, decision: HumanDecision | None = None)`.
  - **Functions:**
    - `allowed_reentry(kind: RequestKind, decision: Decision, stage: Stage) -> tuple[Stage, ...]` (decision 3);
    - `required_approvals(autonomy: str, approve_tests: bool) -> frozenset[RequestKind]` (decision 2).
  - **DB model:** `ApprovalRequest`, table `approval_request`, with columns:
    - `id`, `run_id` (FK);
    - `stage`, `kind` (String 32), `status` (String 16);
    - `payload` (JSON: `summary`, `options`, `artifacts`, `checkpoint_sha`, `suggested_reentry`, `question`,
      `choices`);
    - `requested_at`, `expires_at`;
    - `decided_by`, `decided_at`, `decision`, `comment` (Text), `reentry_stage`;
    - `decision_data` (JSON: `inline_comments`, `plan`, `answer`);
    - index `(status, expires_at)`.
  - `WorkItem.pr_url: String(1000) | None`.

- [ ] **Step 1: Write the failing tests.**
  - `test_wait_status_and_reentry`:
    - `WAIT_STATUS[QUESTION] is AWAITING_INPUT`, `WAIT_STATUS[MANUAL_FIX] is ESCALATED`;
    - `allowed_reentry(PRE_PR, REQUEST_CHANGES, Stage.PR) == (PLAN, TESTS, IMPLEMENT)`;
    - `allowed_reentry(PLAN, REQUEST_CHANGES, Stage.PLAN) == (PLAN,)`;
    - `allowed_reentry(ESCALATION, RETRY, Stage.SONAR) == (PLAN, …, SONAR)`.
  - `test_required_approvals`: the three autonomy levels, plus `approve_tests` adding `tests` to `autonomous`.
  - `test_escalated_can_park`: `check_transition(ESCALATED, PARKED)` does not raise.
  - `test_escalated_waiting_run_recovered`: replaces the M3 assertion in `test_queue`. A stale `ESCALATED` run
    becomes `INTERRUPTED`.
  - `test_put_artifact_versions`:
    - two puts of `plan.json` return 1 and 2;
    - v2 is at `<dir>/<rid>/v2/plan.json`;
    - v1's path is unchanged.
  - `test_approval_request_roundtrip` (model).
  - `test_upgrade_head_sqlite` (existing) still passes with 0004.
  - `test_get_job_carries_autonomy`.
- [ ] **Step 2: Run** `uv run pytest tests/core tests/db tests/launcher -q`. Expected: FAIL on the missing module,
  transition, model and return value.
- [ ] **Step 3: Implement** as in the Interfaces block. Migration 0004 uses `batch_alter_table` for `work_item`.
- [ ] **Step 4: Run Step 2's command** and the full suite. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: approval request model, request kinds, versioned artifacts`.

### Task 3: ApprovalService and expiry sweep

**Files:**
- Create: `app/core/approvals.py`
- Modify: `app/launcher/dispatcher.py` (`tick` calls `expire_due` first), `app/core/runs.py` (`record_pr`)
- Test: `tests/core/test_approvals.py`, `tests/launcher/test_dispatcher.py`

**Interfaces:**
- Consumes: Task 2 types; `RunService.transition`.
- Produces (`app/core/approvals.py`):
  - `class InvalidDecision(ValueError)`; `class NotPending(Exception)`.
  - `ApprovalService(session, clock=utcnow)` with:
    - `create(run_id: int, request: HumanRequest, *, expires_in: timedelta, actor: str = "worker") ->
      ApprovalRequest`: the run must be `RUNNING`; moves it to `WAIT_STATUS[kind]`; audit `approval.requested`.
    - `decide(request_id: int, decision: HumanDecision, *, actor: str) -> ApprovalRequest`: locks the row; raises
      `NotFound`, `NotPending` or `InvalidDecision` (decision 14); validates the plan with `PlanDoc`; moves the run to
      `RUNNING`, or to `CANCELLED` with the error `"<decision> by <actor>: <comment>"`; audit `approval.decided` with
      `{run_id, kind, decision, comment, reentry_stage, checkpoint_sha, artifacts: [{name, version, sha256}]}`.
    - `reply(run_id: int, request_id: int) -> HumanReply`: `cancelled` when the run is terminal or `PARKED` while
      the request is still pending.
    - `expire_due(now: datetime) -> list[int]` (decision 7).
    - `list(status: RequestStatus | None, run_id: int | None, limit: int) -> list[ApprovalRequest]`.
  - `to_request(row) -> HumanRequest`; `to_decision(row) -> HumanDecision`.
  - `RunService.record_pr(run_id: int, *, number: int, url: str, actor: str) -> None`: sets
    `work_item.pr_id = str(number)` and `pr_url`; transitions to `PR_OPEN`; audit `pr.opened`.

- [ ] **Step 1: Write the failing tests** (SQLite session fixture, as in `tests/core/test_runs.py`):
  - `test_create_moves_run_to_wait_state`: one test per kind group (plan → `AWAITING_APPROVAL`, question →
    `AWAITING_INPUT`, escalation → `ESCALATED`); `create` on a non-`RUNNING` run raises `InvalidTransition`.
  - `test_decide_approve_resumes_run_and_audits`: the run is `RUNNING`; the audit payload carries `checkpoint_sha`
    and the artifacts' sha256.
  - `test_decide_reject_cancels_run`: the run is `CANCELLED`; its error is `"reject by me: no"`.
  - `test_decide_rejects_option_not_offered`: `edit` on a pre-PR request raises `InvalidDecision`; the request stays
    pending and the run stays `AWAITING_APPROVAL`.
  - `test_decide_validates_reentry_and_plan`: re-entry `sonar` on `request_changes`; `edit` with an invalid plan; a
    question decided without an answer. Each raises `InvalidDecision`.
  - `test_decide_twice_conflicts`: the second `decide` raises `NotPending`.
  - `test_expire_due_parks_run`: past `expires_at` → the request is `expired` and the run `PARKED` with the error
    `approval <id> expired`; `reply` returns `expired`; a later `decide` raises `NotPending`.
  - `test_reply_cancelled_when_run_ended`.
  - `test_record_pr_sets_pr_open`.
  - `test_dispatcher_tick_expires` (`tests/launcher/test_dispatcher.py`).
- [ ] **Step 2: Run** `uv run pytest tests/core/test_approvals.py tests/launcher/test_dispatcher.py -q`. Expected:
  FAIL with `ModuleNotFoundError: app.core.approvals`.
- [ ] **Step 3: Implement.** `decide` uses `select … with_for_update()` on the request row.
- [ ] **Step 4: Run Step 2's command** and the full suite. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: approval service with decisions, audit and expiry`.

### Task 4: Public API for approvals and artifacts

**Files:**
- Create: `app/api/routes/approvals.py`
- Modify:
  - `app/api/schemas.py`: `ApprovalOut`, `DecisionIn`, `InlineCommentIn`, `ArtifactOut`; `RunOut.pr_url` and
    `pending_approval_id`;
  - `app/api/routes/runs.py`: the two artifact routes;
  - `app/api/main.py`: include the router; the artifact dir comes from settings.
- Test: `tests/api/test_approvals.py`, `tests/api/test_artifacts.py`

**Interfaces:**
- Consumes: `ApprovalService` (Task 3).
- Produces: the routes of decision 14.
  - `DecisionIn` fields:
    - `decision: Decision`;
    - `comment: Text` (max 20000, default "");
    - `reentry_stage: Stage | None`;
    - `inline_comments: list[InlineCommentIn]` (max 200);
    - `plan: dict[str, Any] | None`;
    - `answer: Text | None` (max 20000).
  - `InlineCommentIn` fields: `text` (1–4000), `file` (≤1000), `line` (≥1), `criterion` (pattern `^AC-[1-9][0-9]{0,2}$`).
  - `ApprovalOut` mirrors the row plus `allowed_reentry` computed with `allowed_reentry`.

- [ ] **Step 1: Write the failing tests** (TestClient, `dispatcher_enabled=False`, rows created via services):
  - `test_inbox_lists_pending`.
  - `test_decision_endpoint_statuses`: approve → 200 and the run is `RUNNING`; again → 409; unknown id → 404; option
    not offered → 422 with the request still pending.
  - `test_artifact_latest_and_version`: v1 and v2 of `plan.json`:
    - default → v2 bytes;
    - `?version=1` → v1;
    - the content-type is `text/plain; charset=utf-8` and `nosniff` is set;
    - an unknown name → 404.
  - `test_artifact_storage_outside_dir_refused`: a row whose `storage_ref` points outside the artifact dir → 404.
  - `test_run_out_has_pending_approval_and_pr_url`.
- [ ] **Step 2: Run** `uv run pytest tests/api -q`. Expected: FAIL with 404 (routes missing).
- [ ] **Step 3: Implement.** Map the exceptions: `NotFound` → 404, `NotPending` → 409, `InvalidDecision` → 422.
- [ ] **Step 4: Run Step 2's command** and the full suite. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: approvals inbox, decision endpoint and artifact download`.

### Task 5: Worker client and `wait_for_human`

**Files:**
- Create: `app/worker/human.py`
- Modify:
  - `app/worker/client.py`: Protocol gains `request_human`, `human_reply`, `open_pr`;
  - `app/launcher/inprocess_client.py`: implements them; constructor gains `approval_expiry: timedelta =
    timedelta(hours=24)`, `scm: Callable[[], ScmClient | None] = lambda: None`, `git_base_url: str = ""`;
  - `tests/worker/fakes.py`: `RecordingClient` gains a scripted `decisions: list[HumanDecision | RequestStatus]` and
    an `opened: list[tuple[str, str]]`.
- Test: `tests/worker/test_human.py`, `tests/launcher/test_inprocess.py`

**Interfaces:**
- Consumes: Task 2 types, `ApprovalService`, `RunService.record_pr`.
- Produces:
  - **`ControlPlaneClient`:**
    - `request_human(run_id: int, request: HumanRequest) -> int`;
    - `human_reply(run_id: int, request_id: int, *, wait_s: float) -> HumanReply`;
    - `open_pr(run_id: int, *, title: str, body: str) -> str | None`.
  - **`app/worker/human.py`:**
    - `class RunEnded(Exception)` with `.status: RunStatus`;
    - `@dataclass(frozen=True) class HumanLoop: poll_s: float = 30.0`;
    - `wait_for_human(client: ControlPlaneClient, run_id: int, request: HumanRequest, *, poll_s: float) ->
      HumanDecision` (decision 13);
    - `render_human_feedback(title: str, decision: HumanDecision) -> str`: Markdown `## <title>`, the comment, then
      `### Inline comments` with `- path:line: text` / `- path: text` / `- AC-n: text`;
    - `answer_section(question: str, answer: str) -> str`.
  - **In-process `open_pr`:**
    - no SCM → `None`;
    - URL not under `git_base_url` → `ScmError`;
    - else `create_or_update_pr(repo_url, head=branch, base=base_branch, title, body)`, then `record_pr`, then
      return the URL.

- [ ] **Step 1: Write the failing tests.**
  - `test_wait_for_human_returns_decision`: `RecordingClient` scripted pending ×2 then decided. It returns the
    decision, with three `heartbeat` calls before the replies.
  - `test_wait_for_human_expired_returns_parked`: raises `RunEnded` with `status=PARKED`.
  - `test_wait_for_human_abort_is_cancelled`: decision `abort` → `RunEnded(CANCELLED)`.
  - `test_render_human_feedback`: the exact Markdown for one comment and three inline comments.
  - `test_inprocess_request_and_reply`: a claimed run → `request_human` → the run is `AWAITING_APPROVAL`; `decide` in
    another session → `human_reply(wait_s=2)` returns decided within 1 s.
  - `test_inprocess_open_pr_host_check_and_record`: a fake `ScmClient` records the call; the run is `PR_OPEN` and
    `pr_url` is set; a URL off the host raises `ScmError`; no SCM → `None`.
- [ ] **Step 2: Run** `uv run pytest tests/worker/test_human.py tests/launcher/test_inprocess.py -q`. Expected: FAIL
  on the import.
- [ ] **Step 3: Implement.** The in-process `human_reply` polls `ApprovalService.reply` in a fresh session every
  0.5 s until `wait_s`.
- [ ] **Step 4: Run Step 2's command** and the full suite. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: wait_for_human over the control plane client`.

### Task 6: Pipeline loop refactor (no behaviour change)

**Files:**
- Modify: `app/worker/pipeline.py`
- Test: the existing `tests/worker/*` and `tests/launcher/*`, unchanged

**Interfaces:**
- Produces:
  - In `pipeline.py`, `class _RunLoop` holds the per-run state:
    - `job`, `ws`, `config`, `paths`;
    - `base_sha`, `checkpoint`;
    - `stage_checkpoints: dict[Stage, str]`;
    - `attempts`, `gate_failures`, `iterations`, `tokens`;
    - `feedback`, `queue`;
    - `last_pushed: str | None`, `human_paths: set[str]`.
  - Its methods:
    - `run() -> RunStatus`;
    - `_run_stage(stage) -> tuple[StageReport, GateResult | None, StageOutcome | None]`;
    - `_passed(stage, report) -> RunStatus | None`;
    - `_check_failed(stage, ctx, report, gate) -> RunStatus | None`;
    - `_failed(report) -> RunStatus`;
    - `_escalate(stage, error, *, suggested: Stage | None) -> RunStatus | None`, which keeps today's
      `finish_run(ESCALATED)` until Task 9;
    - `checkpoint_before(stage: Stage) -> str`: the checkpoint of the closest earlier passed stage, else
      `base_sha`; never behind `last_pushed` (decision 11).
  - `run_worker(...)` keeps its signature and builds and runs `_RunLoop`.

- [ ] **Step 1: Run** `uv run pytest -q > /tmp/before.txt; tail -1 /tmp/before.txt`. Expected: all pass (record the
  count).
- [ ] **Step 2: Write `test_checkpoint_before`** (new, `tests/worker/test_pipeline_git.py`). It builds a `_RunLoop`
  directly (importing the private class is acceptable in this one refactor test) and runs it to DONE on a git
  workspace. Then:
  - `checkpoint_before(TESTS)` is PLAN's checkpoint;
  - `checkpoint_before(PLAN)` is `base_sha`;
  - with `last_pushed` set to the IMPLEMENT checkpoint, `checkpoint_before(TESTS)` returns `last_pushed`.

  Run it. Expected: FAIL (no `_RunLoop`).
- [ ] **Step 3: Refactor.** Move the loop body into the methods. Keep every log, artifact and report call in the same
  order.
- [ ] **Step 4: Run the full suite.** Expected: the same count plus one, all passing.
- [ ] **Step 5: Commit:** `refactor: pipeline loop as a class with per-stage checkpoints`.

### Task 7: Plan and tests approvals, change requests

**Files:**
- Modify:
  - `app/worker/pipeline.py`: `run_worker(..., human: HumanLoop | None = None)`; the approval points after PLAN and
    TESTS;
  - `app/worker/agent_stages.py`: the Plan stage stores `plan.json` (versioned);
  - `tests/worker/test_agent_pipeline.py`, `tests/e2e/test_llm_pipeline.py`: the artifact name `plan.json`.
- Test: `tests/worker/test_approvals_flow.py`

**Interfaces:**
- Consumes: `wait_for_human`, `HumanLoop`, `RunEnded`, `render_human_feedback`, `required_approvals`,
  `allowed_reentry`, `JobSpec.autonomy`, `RetryCaps.change_rounds`, `OptionalGates.approve_tests`.
- Produces:
  - `_RunLoop._approve(kind: RequestKind, stage: Stage, content: bytes, artifacts, summary) -> RunStatus | None`:
    returns `None` to continue, or a final status. It handles every decision of decision 1.
  - Constants `MAX_DIFF_ARTIFACT_CHARS = 2_000_000` and `PLAN_EDIT_MESSAGE = "sdlc: plan edited by {actor} (run
    {run_id})"`.

- [ ] **Step 1: Write the failing tests.** Git workspace with a `file://` remote; `RecordingClient` scripts the
  decisions; the handlers write `.sdlc/plan.json` with `VALID` from `tests/gates/test_plan_gate.py`;
  `human=HumanLoop(poll_s=0)`.
  - `test_supervised_asks_plan_and_tests`: approve, approve → DONE. The requests are `[plan, tests]`; the plan
    request's artifacts are `(("plan.json", 1),)`.
  - `test_autonomous_asks_nothing`: `autonomy="autonomous"` → no `request_human`.
  - `test_change_request_reenters_plan_and_reasks`: request_changes (re-entry plan, comment "split T-1"), then
    approve, approve:
    - PLAN ran twice;
    - the second PLAN context's `feedback` contains `## Change request (round 1)` and `split T-1`;
    - the artifact `change-request-1.md` exists;
    - two plan requests.
  - `test_change_request_at_tests_keeps_plan_approval`: tests request_changes (re-entry tests) → Tests re-runs; the
    unchanged plan is not asked again; the log has `plan approval still valid`.
  - `test_edit_plan_commits_human_plan`: an `edit` with a valid plan → the HEAD commit message is
    `sdlc: plan edited by me (run 1)`; `.sdlc/plan.json` equals the edited plan; `plan.json` version 2 is stored.
  - `test_reject_returns_cancelled_without_finish`: returns `CANCELLED`, with no `finish_run` call.
  - `test_change_rounds_cap_removes_option`: `retry_caps.change_rounds=1`; the second plan request's options lack
    `request_changes`.
  - `test_no_human_loop_unchanged`: `human=None` with supervised autonomy → no requests and DONE.
- [ ] **Step 2: Run** `uv run pytest tests/worker/test_approvals_flow.py -q`. Expected: FAIL (`run_worker()` has no
  `human` parameter).
- [ ] **Step 3: Implement.** On `request_changes`:
  - put `change-request-<n>.md`;
  - set `feedback[reentry]`;
  - reset to `checkpoint_before(reentry)`;
  - set `queue = stages_from(reentry)`;
  - drop the checkpoints of stages from `reentry` on.
- [ ] **Step 4: Run** `uv run pytest tests/worker -q`, then the full suite. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: plan and tests approvals with change requests`.

### Task 8: Pre-PR approval, push and PR

**Files:**
- Create: `app/worker/publish.py`
- Modify:
  - `app/worker/pipeline.py`: the PR stage (decision 10);
  - `app/workspace/base.py`, `app/workspace/git.py`: `squash` stays; add `fetch` and `fast_forward` for Task 9 here
    so the workspace API changes once;
  - `app/gates/secrets.py`: two patterns, `sonar-token` `sq[uap]_[0-9a-f]{40}` and `openrouter-key`
    `sk-or-v1-[0-9a-f]{64}`;
  - `tests/worker/fakes.py` (`FakeWorkspace`).
- Test: `tests/worker/test_publish.py`, `tests/workspace/test_git_fetch.py`, `tests/gates/test_secrets.py`

**Interfaces:**
- Consumes: `pre_pr` approvals via `_approve` (Task 7); `client.open_pr` (Task 5); `pre_push_gate`
  (`app/gates/prepush.py`, which gains `ignorable: Sequence[str] = ()` passed through to `check_diff`).
- Produces:
  - `@dataclass(frozen=True) class Publisher` with fields `username: str | None`, `token_file: Path | None`,
    `secret_files: tuple[Path, ...]`.
  - `pr_text(job: JobSpec, plan: PlanDoc | None, summaries: Mapping[Stage, str], flagged: Sequence[str]) ->
    tuple[str, str]`, returning `(title, body)` (decision 9).
  - `publish(ws: Workspace, job: JobSpec, publisher: Publisher, *, onto: str, base_sha: str, message: str, allowed:
    Sequence[str], protected: Sequence[str], ignorable: Sequence[str]) -> str`. It squashes, runs the gate, pushes,
    and returns the pushed SHA. It raises `PushRejected(findings: tuple[str, ...])` and never includes secret text.
  - `Workspace.fetch(url: str, branch: str, *, username: str | None = None, token_file: Path | None = None) -> str`:
    the remote branch's SHA, fetched into `refs/sdlc/remote`.
  - `Workspace.fast_forward(sha: str) -> None`: `merge --ff-only`.
  - `run_worker(..., publisher: Publisher | None = None)`.

- [ ] **Step 1: Write the failing tests.**
  - `test_pr_text_template`:
    - the title is the plan title, ≤ 72 characters;
    - the body has the headers `## Request`, `## Acceptance criteria` (`- AC-1: …`), `## Quality gates` (one line
      per summary) and `## Build files changed`;
    - the body is capped at 60,000 characters.
  - `test_pr_stage_pushes_after_approval` (`file://` remote, supervised, everything approved):
    - the remote has `agent/wi-1` whose tip is one squashed commit on top of `main` with the title as subject;
    - `open_pr` was called once with that title;
    - the PR stage summary starts with `pr: pushed`.
  - `test_pr_stage_request_changes_reenters_implement`: pre-PR request_changes, then approve → IMPLEMENT and the
    gates re-ran; one push.
  - `test_pr_stage_abort_pushes_nothing`: the remote has no `agent/wi-1`; returns `CANCELLED`.
  - `test_pr_stage_secret_in_diff_blocks_push`:
    - the implementer handler writes the content of a secret file into `src/main/S.java`;
    - result: `FAILED`, a summary containing `exact secret value 0`, and nothing pushed;
    - the summary does not contain the secret.
  - `test_autonomous_pushes_without_request`.
  - `test_fetch_and_fast_forward`: a commit pushed to the remote by another clone → `fetch` returns its SHA, and
    `fast_forward` moves HEAD.
  - `test_secret_patterns_sonar_openrouter`.
- [ ] **Step 2: Run** `uv run pytest tests/worker/test_publish.py tests/workspace/test_git_fetch.py
  tests/gates/test_secrets.py -q`. Expected: FAIL on the import.
- [ ] **Step 3: Implement.**
  - `diff.patch` is `ws.diff_text(base_sha, max_chars=MAX_DIFF_ARTIFACT_CHARS)`, plus `\n[truncated]\n` when cut.
  - The pre-PR content hash is the sha256 of the patch bytes plus `pr.md`.
  - `publish` reads each secret file with `read_secret_file`, skipping missing ones. It squashes `onto` (the last
    push, else `base_sha`) with `message`, then calls `pre_push_gate(ws, base_sha, …)` and `ws.push(job.repository_url,
    job.run_branch, …)`.
  - The pipeline sets `last_pushed` and `checkpoint` to the pushed SHA, then: `open_pr`, `stage_finished(PR)`,
    `finish_run(DONE)`.
- [ ] **Step 4: Run Step 2's command** and the full suite. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: pre-PR approval, squash, pre-push gate, push and PR`.

### Task 9: Escalation actions and human commits

**Files:**
- Modify: `app/worker/pipeline.py` (`_escalate`, `_manual_fix`, human paths in `_Paths`)
- Test: `tests/worker/test_escalations.py`, `tests/worker/test_gate_loop.py` (the cap tests gain a `human=None`
  assertion that they are unchanged)

**Interfaces:**
- Consumes: `publish`, `Workspace.fetch` and `fast_forward` (Task 8); `wait_for_human`.
- Produces:
  - `_RunLoop._escalate(stage, error, *, suggested)`, which waits when `human` is set (decision 11).
  - `_Paths.protected_for(stage, human_paths)`, which appends the human paths for agent stages (PLAN, TESTS,
    IMPLEMENT).
  - `TRIAGE_REENTRY: Mapping[str, Stage]` = `{"test_bug": TESTS, "spec_ambiguity": PLAN, "env_issue": BUILD}`.

- [ ] **Step 1: Write the failing tests** (`ScriptedGates` from `tests/worker/test_gate_loop.py`, a `file://`
  remote, `publisher` set):
  - `test_cap_escalation_retry_with_hint`:
    - STYLE fails 4 times (cap 3) → an escalation request with `suggested_reentry=implement`;
    - retry with comment "use final" → IMPLEMENT's feedback contains `## Hint from a human` and `use final`;
    - STYLE passes → DONE;
    - the escalation's artifacts include the last `feedback-N.md`.
  - `test_token_budget_escalation_retry_resets_tokens`.
  - `test_triage_escalation_suggests_tests`: a `test_bug` → `suggested_reentry=tests`.
  - `test_fix_by_hand_resume`:
    - fix_by_hand → the remote has `agent/wi-1`, and the `manual_fix` request summary names it;
    - the test pushes a human commit to `src/main/App.java` from another clone, then answers `resume` (re-entry
      build);
    - HEAD equals the human commit, and BUILD ran on it;
    - a later IMPLEMENT attempt that writes `src/main/App.java` fails the diff gate with `protected:
      src/main/App.java`.
  - `test_resume_rejects_diverged_branch`: the remote branch is force-reset to `main` → `FAILED`, with a summary
    containing `does not descend from the pushed commit`.
  - `test_resume_rejects_protected_human_change`: the human commit touches `.gitea/workflows/x.yml` → `FAILED`, with
    `protected: .gitea/workflows/x.yml`.
  - `test_reentry_never_resets_behind_push`: after fix_by_hand and resume, a pre-PR request_changes with re-entry
    plan → the reset target is the pushed SHA; the final push succeeds (fast-forward).
  - `test_escalation_abort`: returns `CANCELLED`.
- [ ] **Step 2: Run** `uv run pytest tests/worker/test_escalations.py -q`. Expected: FAIL (escalation still calls
  `finish_run(ESCALATED)`).
- [ ] **Step 3: Implement** decision 11. A diverged branch, a failed human diff gate, or a push rejected by the gate
  is a stage error (`FAILED`).
- [ ] **Step 4: Run** `uv run pytest tests/worker -q` and the full suite. Expected: PASS; the `human=None` tests are
  unchanged.
- [ ] **Step 5: Commit:** `feat: escalation actions: retry with hint, fix by hand, abort`.

### Task 10: `ask_human` tool and questions

**Files:**
- Modify:
  - `app/agents/openhands/tools.py`: `AskHumanAction`, `AskHumanObservation`, `AskHumanExecutor(output_path)`,
    `AskHumanTool` registered as `sdlc_ask_human`; `tool_specs(..., question_output: Path | None = None)`;
  - `app/agents/profiles.py`: `ToolName` adds `"ask_human"`; `question_output: str | None`; `bind(...,
    question_output=None)`;
  - `app/agents/openhands/runner.py`: pass it through;
  - `app/agents/profiles/{planner,test_writer,implementer}.yaml`: add `ask_human`;
  - `app/agents/prompts/{planner,test_writer,implementer}.md`: one rule, "If the request is ambiguous in a way that
    changes the result, call `ask_human` once, before changing files, with one precise question and the options you
    see; then call `finish`.";
  - `app/worker/agent_stages.py`: bind `question_output = state/question-<stage>-<attempt>.json`, delete it before
    the run, and return `StageOutcome(question=...)` when it exists;
  - `app/worker/pipeline.py`: `StageOutcome.question: AgentQuestion | None = None` and the question handling of
    decision 12.
- Test: `tests/agents/test_tools.py`, `tests/agents/test_profiles.py`, `tests/worker/test_agent_stages.py`,
  `tests/worker/test_questions.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class AgentQuestion(question: str, options: tuple[str, ...])` in
    `app/worker/pipeline.py`;
  - `MAX_QUESTIONS_PER_STAGE = 3`.

- [ ] **Step 1: Write the failing tests.**
  - `test_ask_human_executor_writes_json`: invalid input (an empty question, 11 options) → an error observation;
    valid input → the file holds `{"question": …, "options": […]}` and the observation is
    `question recorded; call finish`.
  - `test_profiles_have_ask_human`: planner, test writer and implementer have it; the reviewer does not.
  - `test_stage_returns_question`: a `FakeRunner` script writes the question file → the outcome's `question` is set
    and `report.passed` is false.
  - `test_question_answered_reruns_stage`:
    - an answer → the same stage runs again, with feedback containing `## Answer from a human` plus the question and
      answer;
    - it is not counted in `gate_failures`;
    - the request has `kind=question` and `choices=options`.
  - `test_question_cap_and_no_human_fail`: a fourth question → `FAILED` with `needs input:`; `human=None` → `FAILED`.
- [ ] **Step 2: Run** `uv run pytest tests/agents tests/worker/test_agent_stages.py tests/worker/test_questions.py
  -q`. Expected: FAIL.
- [ ] **Step 3: Implement**, following the `SubmitReviewTool` pattern.
- [ ] **Step 4: Run Step 2's command** and the full suite, including `tests/agents/test_sdk_contract.py`. Expected:
  PASS.
- [ ] **Step 5: Commit:** `feat: ask_human tool and questions to the human`.

### Task 11: Wiring, end-to-end tests, docs

**Files:**
- Modify:
  - `app/launcher/inprocess.py`:
    - `default_worker_fn` passes `human=HumanLoop()`;
    - it passes `publisher=Publisher(settings.git_username, settings.git_token_file, <existing secret files>)`;
    - the client factory passes `scm` (a `GiteaClient` when `git_api_token_file` is set), `git_base_url` and
      `approval_expiry`.
  - `app/api/main.py`, `app/worker/main.py`: the same client wiring.
  - `tests/api/test_e2e.py`: now drives the approvals through the API.
  - `tests/launcher/test_inprocess.py`: runs that must not wait use autonomy `autonomous`.
  - `conftest.py`, `pyproject.toml`: the marker `gitea` with `SDLC_GITEA_TESTS`.
  - Docs:
    - `CLAUDE.md` (commands);
    - `docs/dev-setup.md` (§5 approvals with curl; §6 M6 row);
    - `docs/architecture.md`:
      - §6: request kinds, escalation actions;
      - §8: `approval_request` columns, `work_item.pr_url`;
      - §9: `request_human`, `human_reply`, `open_pr`;
      - §10: `ESCALATED` waits;
      - §11: pushes;
      - §12.2: the secret files list;
      - §17: decision-log lines for decisions 1, 7, 8, 9, 11 and 12;
    - `docs/roadmap.md`:
      - M6 done-when note: automated, with the manual run by the user later;
      - deferrals: PR-writer agent, notifications.
- Create: `tests/e2e/test_gitea_e2e.py`

**Interfaces:**
- Consumes: everything above.

- [ ] **Step 1: Write the failing tests.**
  - `test_run_goes_to_done_through_dispatcher` (rewritten, offline, `file://` remote, supervised):
    1. POST the run → poll until `AWAITING_APPROVAL` with `pending_approval_id`;
    2. GET the approval: kind `plan`;
    3. POST `request_changes` (re-entry `plan`, comment "again") → a second plan approval appears;
    4. approve → a tests approval → approve → a pre_pr approval → approve;
    5. → `DONE`. The remote has `agent/wi-1`; the audit actions contain `approval.requested` and
       `approval.decided`.
  - `test_pending_run_parks_after_expiry` (API, `approval_expiry_h=0.0001`): → `PARKED`.
  - `test_gitea_pr_flow` (markers `gitea`; settings from `.env`; dummy stages and `ScriptedGates` via `run_inline` in
    a thread; decisions through the public API):
    - a plan change request, then approvals → the run is `DONE`;
    - the Gitea API lists an open PR with head `agent/wi-<n>` and base `main` whose title matches;
    - `RunOut.pr_url` equals its `html_url`;
    - the test closes the PR and deletes the branch afterwards (admin token file).
- [ ] **Step 2: Run** `uv run pytest tests/api/test_e2e.py -q`, then `SDLC_GITEA_TESTS=1 uv run pytest -m gitea -q`.
  Expected: FAIL, because the run never pauses and nothing is pushed.
- [ ] **Step 3: Implement the wiring**, update the launcher tests, and write the docs.
- [ ] **Step 4: Run:**
  - `uv run pytest -q`;
  - `uv run ruff check . && uv run ruff format --check . && uv run mypy app`;
  - `SDLC_GITEA_TESTS=1 uv run pytest -m gitea -q`;
  - `SDLC_JAVA_TESTS=1 uv run pytest -m "java and not sonar and not llm" -q`.

  Expected: all pass. The Gitea run shows a real PR (record its URL in the ledger).
- [ ] **Step 5: Commit:** `feat: wire human loop, push and PR; e2e on Gitea; docs for M6`.
