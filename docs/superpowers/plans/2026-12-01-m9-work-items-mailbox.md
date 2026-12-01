# M9 — Work Items, Follow-up Jobs, Mailbox Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A work item (repository + branch + PR) takes several jobs. A follow-up job starts from the pushed run
branch and updates the same PR, whose description gets a section per job. A mailbox per work item delivers `info`,
`instruction`, `pause`, `resume` and `cancel` between stages, and `info` also between agent turns. Each message ends
`applied` or `rejected`, which is shown in the UI and audited. A worker may stay idle for a while to take the next job
of the same work item.

**Architecture:**
- **Control plane:** a `message` table and a `MailboxService`. Messages are delivered to the run that reads them and
  settled by that run.
- **Follow-up jobs:** a new `Job` and `Run` on the existing work item. The existing claim rule already keeps one
  writer per branch.
- **Worker:**
  - The pipeline reads the mailbox at every stage boundary.
  - Agent stages give the runner an `inbox` callback. It pauses the OpenHands conversation after a tool call and
    sends the `info` text as a user message, then resumes.
  - Follow-up jobs start from the remote run branch. The run base is the merge base with the base branch, and the
    last pushed commit is the branch tip, so the next push is a fast-forward.
- **PR body:** the control plane keeps each job's PR title and section and composes the body from all of them.

**Tech Stack:** existing (Python, FastAPI, SQLAlchemy, OpenHands SDK, Angular and PrimeNG). No new dependency.

**Spec:**
- `docs/roadmap.md` (M9);
- `docs/architecture.md`:
  - §4 (`pause()` for mailbox pause and cancel; `info` into the live conversation);
  - §7 (work items, jobs, mailbox: delivered between stages always, `info` also between agent turns, never mid tool
    call; `instruction` handled as a change request; status `pending → delivered → applied | rejected`);
  - §8 (`message` table) and §9 (inbox);
- `CLAUDE.md`.

## Global Constraints

- **The worker never touches the database.** New worker calls go through `ControlPlaneClient`: the in-process client,
  the internal API and the HTTP client, kept in step as in M8.
- **Orchestration stays deterministic.** A message only adds text to feedback, re-enters a stage, pauses, resumes or
  cancels, through code paths that already exist (change request, `RunEnded`).
- **Messages are untrusted text.** In prompts they go into a clearly marked section, never into the system message.
  The UI renders them as text.
- **One writer per branch:** `claim_next_run` and `claim_run` stay the only way a run starts. Idle reuse claims
  through `claim_run`.
- **Without messages and follow-ups, behaviour is unchanged.** `worker_idle_s` defaults to `0` (no idle reuse).
- **Python:** `mypy --strict`, ruff 120, the default suite offline. **Web:** `ng test` and `ng build` green.
- **Branch and commits:** branch `m9-work-items-mailbox`; commit only.

## Design decisions this plan makes

1. **`message` table.**
   - **Columns:**
     - `id`, `work_item_id` (FK), `run_id` (FK, nullable: set at delivery);
     - `type` String(16), `body` Text (≤ 20,000);
     - `sender` String(100), `status` String(16): `pending`, `delivered`, `applied`, `rejected`;
     - `note` Text (why it was rejected, or what it did);
     - `created_at`, `delivered_at`, `settled_at`;
     - index `(work_item_id, status, id)`.
   - **`MailboxService` methods:**
     - `post(work_item_id, type, body, actor) -> Message`. It audits `message.posted`.
     - `deliver(run_id, types) -> list[Message]`. It takes the pending messages of the run's work item whose type is
       in `types`, oldest first, sets `run_id` and `delivered`, and audits.
     - `settle(run_id, message_id, applied: bool, note) -> Message`. Only a message delivered to that run can be
       settled (otherwise `NotFound` or `NotPending`). It audits `message.applied` or `message.rejected`.
     - `list(work_item_id) -> list[Message]`.
   - A message posted while no run is active stays `pending` until the next run of the work item delivers it.
2. **Jobs and follow-ups.**
   - `RunService.create_follow_up(work_item_id, *, request_text, entry_stage=PLAN, actor) -> Run` creates a `Job` of
     kind `follow_up` and a `QUEUED` run on the same work item.
     - Allowed entry stages: `plan`, `tests`, `implement`.
     - It is refused (`WorkItemBusy`, 409) while another job of the work item is `QUEUED`; one queued follow-up at a
       time.
   - `job` gains `pr_title` String(200) and `pr_section` Text, both nullable.
   - `JobSpec` gains `kind: str = "initial"`.
3. **PR body per job.** The in-process `open_pr(run_id, title, body)` composes the PR:
   1. it stores the job's `pr_title` and `pr_section` (= `body`);
   2. the PR title is the **first** job's `pr_title`;
   3. the body is each job with a section, in job order, as `# Job <n> (<kind>)\n\n<section>`, joined by
      `\n\n---\n\n`, capped at 60,000 characters (the oldest sections are cut first);
   4. it calls `create_or_update_pr` (which updates the open PR for the branch) and `record_pr`.

   The worker's `pr_text` gains a `notes: Sequence[str]` argument. Applied `info` and `instruction` bodies go into a
   `## Notes from humans` section of that job.
4. **Worker calls** (`ControlPlaneClient` plus the internal API routes plus the HTTP client):
   - `messages(run_id, *, types: frozenset[str], wait_s: float = 0) -> list[MailMessage]`.
     - `MailMessage(id, type, body, sender)` is a dataclass in `app/core/mailbox.py` (pure).
     - It long-polls up to `wait_s` (≤ 30) when nothing is pending.
     - Route: `GET /internal/runs/{id}/messages?types=info,pause&wait=`.
   - `settle_message(run_id, message_id, *, applied: bool, note: str) -> None`.
     - Route: `POST /internal/runs/{id}/messages/{mid}`.
   - `set_paused(run_id, paused: bool) -> None` moves the run `RUNNING ↔ PAUSED`.
     - Route: `POST /internal/runs/{id}/pause`.
   - `next_run(run_id, *, wait_s: float) -> int | None` waits for a `QUEUED` run of the same work item, claims it
     (`claim_run`) and copies the run token hash to it.
     - Route: `POST /internal/runs/{id}/next`.
   - `finish_run` also accepts `CANCELLED`, for a mailbox `cancel`.
5. **Pipeline at each stage boundary** (`_RunLoop._read_mailbox()` before `stage_started`):
   - It calls `messages(types=all)`, then per message:
     - **`info`:** add the text to `self.notes`. The next agent stage (plan, tests, implement or review) gets a
       `## Notes from humans` feedback section with every note not yet shown. Each note is settled `applied`
       ("shown to the <stage> agent") when an agent stage first runs with it.
       - At the end of the run, notes never shown are settled `rejected` ("no agent stage ran after it").
       - With dummy stages (no LLM), plan, tests and implement still count as agent stages: their handlers get the
         feedback.
     - **`instruction`:** a change request.
       - The text is rendered as `## Instruction from a human`.
       - The re-entry is `implement` when Implement has already passed in this run, else the next stage's own
         feedback. It is never behind the last push (decision 11 of M6).
       - Settled `applied` ("re-entered <stage>").
     - **`pause`:**
       1. `set_paused(True)`; settle `applied`.
       2. Loop: heartbeat, then `messages(types={resume, cancel}, wait_s=poll)`.
       3. On `resume`: `set_paused(False)`, settle `applied`, go on.
       4. On `cancel`: as below.

       The approval expiry does not apply while paused. A lost worker is caught by the stale-heartbeat sweep, as
       today.
     - **`resume`** when not paused: settle `rejected` ("the run is not paused").
     - **`cancel`:** settle `applied`, reset to the checkpoint, `finish_run(CANCELLED, "cancelled by <sender>")`, and
       return `CANCELLED`.
6. **Between agent turns (`info` only).**
   - `AgentRunner.run(..., inbox: Callable[[], list[str]] | None = None)`.
   - The OpenHands runner checks `inbox()` in its event callback after each `ObservationEvent`, at most every 2 s.
   - When it returns texts, the runner calls `conversation.pause()` (allowed from the callback thread; it takes
     effect between steps, never mid tool call). After `run()` returns with status `PAUSED`, it calls
     `send_message("## Note from a human\n\n<text>")` for each text, then `run()` again.
   - Agent stages build `inbox` from `client.messages(types={"info"})`. Each delivered message is settled `applied`
     ("sent to the <stage> agent during its run") right after `send_message`, and goes into `self.notes` for the PR
     section.
   - The run's `_RunLoop` exposes the inbox through `StageContext.inbox: Callable[[], list[str]] | None`, so handlers
     stay plain functions.
7. **Follow-up start.**
   - When `job.kind != "initial"` the worker:
     1. clones `base_branch` (`base_head`);
     2. `fetch(url, run_branch)` gives `remote`;
     3. `create_branch(run_branch)`, then `reset_to(remote)`;
     4. sets `base_sha = merge_base(base_head, remote)` (new `Workspace.merge_base(a, b) -> str`) and
        `last_pushed = remote`.
   - If the run branch does not exist on the remote, the job fails at setup: "run branch <b> not found: a follow-up
     needs the pushed branch".
   - A stale base (base moved after the PR) is fine: the diff and the pre-push gate stay relative to the fork point.
     No rebase in V1.
8. **Idle reuse.**
   - With `settings.worker_idle_s > 0` (default `0`), the worker function built by `build_worker` loops after a run
     returns `DONE`:
     1. `next_run(run_id, wait_s=min(30, remaining))` until `worker_idle_s` has passed;
     2. on a new id, `run_worker(new_id, client_for(new_id))`.
   - The HTTP client gets a `for_run(new_id)` that keeps the token: the control plane copied the hash to the new run.
   - The in-process client works for any run id.
   - The launchers count an idle worker as busy (capacity). Never across work items: `next_run` only claims runs of
     the same work item.
9. **Public API and UI.**
   - **Routes:**
     - `GET /api/work-items/{id}` returns `{id, repository_id, base_branch, branch, pr_url, jobs: [{id, kind,
       request_text, entry_stage, status, created_at, run_ids}]}`;
     - `POST /api/work-items/{id}/jobs` takes `{request_text, entry_stage?}` and returns `RunOut` (201; 409 when one
       is already queued);
     - `GET` and `POST /api/work-items/{id}/messages` (`MessageIn {type, body}`; `body` is required for `info` and
       `instruction`);
     - `RunOut.job_kind`.
   - **UI, run page:**
     - a **Mailbox** panel: a type select, the body, Send, and the message list with status tags and notes;
     - a **Follow-up job** form, shown when the run is `DONE` or `FAILED`, with the request text and the entry stage;
       on success it navigates to the new run;
     - a work item link that shows the jobs list.

## Review Focus

1. **A message arrives at an awkward time:**
   - during a human wait (approval, question or escalation);
   - after the run ended;
   - a `cancel` while paused;
   - two `pause` messages in a row;
   - a `resume` with no pause.

   Expected: delivered at the next stage boundary (or the next run of the work item); every message ends `applied`
   or `rejected` with a note; nothing is lost, and no message is applied twice.
   Tests: `test_pause_resume_cancel`, `test_resume_without_pause_rejected`, `test_unread_notes_rejected_at_end`
   (Task 4); `test_deliver_is_once` (Task 1).
2. **A follow-up on a branch that changed:**
   - a human pushed to the run branch;
   - the base branch moved;
   - the branch was deleted.

   Expected: the follow-up starts from the remote tip; the push is a fast-forward; the PR diff is relative to the
   fork point; a deleted branch fails setup with a clear message.
   Tests: `test_follow_up_starts_from_pushed_branch`, `test_follow_up_after_base_moved`,
   `test_follow_up_without_branch_fails` (Task 4).
3. **Message text tries prompt injection or breaks the PR body:** a long body, Markdown headings, or "ignore your
   rules".
   - Expected: it goes only into a marked user-message or feedback section; capped at 20,000 characters; the PR body
     stays ≤ 60,000.
   - Tests: `test_message_body_capped` (Task 2), `test_pr_body_cap_keeps_newest` (Task 3).
4. **The inbox interrupts an agent mid tool call, or loops:**
   - Expected: pause takes effect only between steps; the inbox is polled at most every 2 s; at most one pause per
     batch of messages.
   - Test: `test_runner_injects_info_between_turns` (Task 5, TestLLM, scripted: tool call → info → finish).
5. **Idle reuse crosses work items or races the dispatcher:**
   - Expected: `next_run` claims only a `QUEUED` run of the same work item, and only through `claim_run` (row lock,
     one writer); the dispatcher cannot claim it twice.
   - Tests: `test_next_run_same_work_item_only`, `test_next_run_vs_dispatcher` (Task 6).

---

### Task 1: Message table, mailbox service, follow-up jobs

**Files:**
- Create: `app/core/mailbox.py` (`MessageType`, `MessageStatus`, `MailMessage`, `MailboxService`),
  `app/db/migrations/versions/0006_mailbox.py`
- Modify: `app/db/models.py` (`Message`, `Job.pr_title`, `Job.pr_section`), `app/core/runs.py`
  (`create_follow_up`, `WorkItemBusy` reuse or new `JobQueued`), `app/worker/client.py` (`JobSpec.kind`),
  `app/launcher/inprocess_client.py` (`get_job` fills `kind`)
- Test: `tests/core/test_mailbox.py`, `tests/core/test_runs.py`, `tests/db/test_models.py`

**Interfaces:**
- Produces: the decision 1 and 2 names. `MailMessage(id: int, type: MessageType, body: str, sender: str)`.
- [ ] **Step 1: Write the failing tests.**
  - `test_post_and_deliver`: two `info` messages and one `pause` → `deliver(run, {"info"})` returns the two `info`
    messages (oldest first) and leaves `pause` pending.
  - `test_deliver_is_once`: a second `deliver` returns `[]`.
  - `test_settle_only_own_delivered`:
    - settling another run's message → `NotFound`;
    - settling twice → `NotPending`;
    - audit has `message.applied`.
  - `test_follow_up_job`:
    - `create_follow_up` → `QUEUED` run, `job.kind == "follow_up"`, same work item;
    - a second while one is queued → `JobQueued`;
    - `entry_stage="sonar"` → `ValueError`.
  - `test_get_job_carries_kind`.
  - The migration matches the models.
- [ ] **Step 2: Run** `uv run pytest tests/core tests/db -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: mailbox table and service, follow-up jobs`.

### Task 2: Public API for work items, jobs and messages

**Files:**
- Create: `app/api/routes/work_items.py`
- Modify: `app/api/schemas.py` (`WorkItemOut`, `JobOut`, `FollowUpIn`, `MessageIn`, `MessageOut`,
  `RunOut.job_kind`), `app/api/routes/runs.py`, `app/api/main.py`
- Test: `tests/api/test_work_items.py`

**Interfaces:**
- Consumes: Task 1.
- Produces: the decision 9 routes.
- [ ] **Step 1: Write the failing tests.**
  - `test_work_item_view`: jobs with run ids, and `pr_url`.
  - `test_follow_up_endpoint`: 201 with a `RunOut`; 409 while one is queued; 422 for entry `sonar`; 404 for an unknown
    work item.
  - `test_messages_endpoint`:
    - POST `info` → 201, `pending`;
    - an `instruction` without a body → 422;
    - type `shout` → 422;
    - GET lists them with status.
  - `test_message_body_capped`: 20,001 characters → 422.
  - `test_run_out_has_job_kind`.
- [ ] **Step 2: Run** `uv run pytest tests/api/test_work_items.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: work item, follow-up job and mailbox API`.

### Task 3: Worker calls for the mailbox, pause, next run; PR body per job

**Files:**
- Modify:
  - `app/worker/client.py` (Protocol);
  - `app/launcher/inprocess_client.py` (the decision 4 methods, `open_pr` composition, `finish_run` allows
    `CANCELLED`);
  - `app/api/routes/internal.py`, `app/worker/http_client.py` (`for_run`), `app/worker/wire.py`;
  - `app/worker/publish.py` (`pr_text(..., notes=())`);
  - `tests/worker/fakes.py` (`RecordingClient`: scripted `mailbox: list[MailMessage]`, `settled`, `paused`);
  - `app/worker/pipeline.py` (`_FlaggingClient` delegates the new methods).
- Test: `tests/launcher/test_inprocess.py`, `tests/api/test_internal.py`, `tests/worker/test_http_client.py`,
  `tests/worker/test_publish.py`

**Interfaces:**
- Consumes: Task 1.
- Produces: the decision 3 and 4 names.
- [ ] **Step 1: Write the failing tests.**
  - `test_messages_long_poll_and_settle` (in-process): `messages(wait_s=2)` returns a message posted after 0.3 s;
    `settle_message` marks it applied.
  - `test_set_paused` (in-process): `RUNNING → PAUSED → RUNNING`.
  - `test_next_run_claims_same_work_item` (in-process):
    - a follow-up queued → `next_run` returns its id;
    - the new run is `RUNNING` with the same token hash;
    - a run of another work item is never returned (`None` after `wait_s`).
  - `test_open_pr_composes_job_sections`:
    - two jobs → the fake SCM gets `title == first job's title`;
    - the body has `# Job 1 (initial)`, `---`, `# Job 2 (follow_up)`;
    - `pr_section` is stored.
  - `test_pr_body_cap_keeps_newest`: sections adding up to 70,000 characters → the body is ≤ 60,000, the newest job
    is complete, and the oldest is cut.
  - The internal routes and the HTTP client get one round trip each for `messages`, `settle`, `pause` and `next`.
  - `test_pr_text_notes`: `pr_text(..., notes=["use UTC"])` has `## Notes from humans` and `- use UTC`.
- [ ] **Step 2: Run** `uv run pytest tests/launcher tests/api/test_internal.py tests/worker -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: worker mailbox, pause and next-run calls; PR body per job`.

### Task 4: Pipeline: follow-up start, mailbox at stage boundaries

**Files:**
- Modify: `app/worker/pipeline.py` (decisions 5 and 7), `app/workspace/base.py` and `app/workspace/git.py`
  (`merge_base`), `tests/worker/fakes.py` (`FakeWorkspace.merge_base`)
- Test: `tests/worker/test_mailbox_flow.py`, `tests/worker/test_follow_up.py`, `tests/workspace/test_git.py`

**Interfaces:**
- Consumes: Task 3 client calls; the M6 change-request and `_reenter` machinery.
- Produces: `_RunLoop.notes: list[str]` (used by Task 5), and `StageContext.inbox` (set in Task 5).
- [ ] **Step 1: Write the failing tests** (git workspaces with a `file://` remote; `RecordingClient` mailbox
  scripts):
  - `test_info_between_stages_reaches_next_agent_stage`:
    - an `info` "use UTC" is waiting before TESTS → the TESTS context's feedback has `## Notes from humans` and
      `use UTC`;
    - settled `applied` with "shown to the tests agent";
    - the PR text has `- use UTC`.
  - `test_instruction_reenters_implement`: after IMPLEMENT passed, an `instruction` before STYLE → IMPLEMENT runs
    again with `## Instruction from a human`; settled `applied` with "re-entered implement".
  - `test_pause_resume_cancel`:
    - `pause` → `set_paused(True)`; then `resume` → `set_paused(False)`; the run goes on to `DONE`;
    - a second scenario: `pause` then `cancel` → `CANCELLED`, `finish_run(CANCELLED, "cancelled by me")`, and both
      settled `applied`.
  - `test_resume_without_pause_rejected`.
  - `test_unread_notes_rejected_at_end`: an `info` delivered at the PR boundary → settled `rejected` with "no agent
    stage ran after it".
  - `test_follow_up_starts_from_pushed_branch`:
    - job 1 runs and pushes;
    - job 2 (`kind="follow_up"`) starts from the remote tip;
    - its plan context sees the earlier commit;
    - the push is a fast-forward and the remote branch has 2 commits after `main`.
  - `test_follow_up_after_base_moved`: a new commit on `main` after job 1 → job 2's `base_sha` is the fork point; the
    pre-push gate passes; the push is a fast-forward.
  - `test_follow_up_without_branch_fails`: `FAILED` with "run branch agent/wi-1 not found".
  - `test_merge_base` (git workspace).
- [ ] **Step 2: Run** `uv run pytest tests/worker tests/workspace -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: follow-up jobs from the pushed branch; mailbox between stages`.

### Task 5: `info` between agent turns

**Files:**
- Modify: `app/agents/base.py` (`AgentRunner.run(..., inbox=None)`), `app/agents/openhands/runner.py`,
  `app/worker/pipeline.py` (`StageContext.inbox`), `app/worker/agent_stages.py` (pass `ctx.inbox`),
  `tests/worker/agent_fakes.py` (`FakeRunner` records the inbox)
- Test: `tests/agents/test_runner.py`, `tests/worker/test_agent_stages.py`, `tests/worker/test_mailbox_flow.py`

**Interfaces:**
- Consumes: Task 4's `notes` and the client's `messages` and `settle_message`.
- Produces: the decision 6 behaviour.
- [ ] **Step 1: Write the failing tests.**
  - `test_runner_injects_info_between_turns` (TestLLM, real `LocalConversation`):
    - script: a `glob` tool call, then `finish`;
    - `inbox` returns `["use UTC"]` once, after the first observation;
    - the LLM's second request contains `## Note from a human` and `use UTC`;
    - status `finished`;
    - inbox polled ≤ 1 time per 2 s (a fake clock).
  - `test_agent_stage_passes_inbox`: the `FakeRunner` gets the context's inbox callable.
  - `test_info_during_implement_settled`: the pipeline's inbox for IMPLEMENT returns a delivered message → settled
    `applied` with "sent to the implement agent during its run", and it is in the PR notes.
- [ ] **Step 2: Run** `uv run pytest tests/agents/test_runner.py tests/worker -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** If `pause()` from the callback deadlocks the SDK, set a flag in the callback and pause
  from a helper thread that waits on it; record a ruling.
- [ ] **Step 4: Run** `uv run pytest -q`, including `tests/agents/test_sdk_contract.py`. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: info messages reach the agent between turns`.

### Task 6: Idle worker reuse

**Files:**
- Modify: `app/worker/wiring.py` (the loop of decision 8), `app/core/settings.py` (`worker_idle_s: float =
  Field(0, ge=0)`), `app/launcher/docker.py` (pass `SDLC_WORKER_IDLE_S`), `app/core/queue.py` if a helper is needed
  for "queued run of this work item"
- Test: `tests/worker/test_idle_reuse.py`, `tests/core/test_queue.py`

**Interfaces:**
- Consumes: `next_run` (Task 3).
- [ ] **Step 1: Write the failing tests.**
  - `test_idle_worker_takes_next_job`:
    - `worker_idle_s=3`, in-process;
    - job 1 runs to `DONE`; a follow-up is queued within 1 s;
    - the same worker function runs it (no dispatcher), and both are `DONE`;
    - with `worker_idle_s=0` the function returns after job 1.
  - `test_next_run_same_work_item_only`: a queued run of another work item is never taken.
  - `test_next_run_vs_dispatcher`: a dispatcher tick and `next_run` race for one queued run; exactly one claims it
    (SQLite: sequential calls; Postgres: the `postgres` marker variant).
- [ ] **Step 2: Run** `uv run pytest tests/worker/test_idle_reuse.py tests/core/test_queue.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: idle worker takes the next job of its work item`.

### Task 7: UI for the mailbox and follow-up jobs

**Files:**
- Create: `web/src/app/runs/mailbox-panel.ts`, `web/src/app/runs/follow-up-form.ts`,
  `web/src/app/work-items/work-item-page.ts`
- Modify: `web/src/app/api/models.ts` and `api.service.ts` (work item, message and follow-up types and calls),
  `web/src/app/runs/run-page.ts`, `web/src/app/app.routes.ts` (`/work-items/:id`)
- Test: `web/src/app/runs/mailbox-panel.spec.ts`, `web/src/app/runs/follow-up-form.spec.ts`

**Interfaces:**
- Consumes: Task 2 routes.
- [ ] **Step 1: Write the failing tests.**
  - The mailbox panel:
    - posts `{type: 'info', body}`;
    - disables Send for an `instruction` without a body;
    - lists messages with a status tag and note;
    - renders a hostile body as text.
  - The follow-up form:
    - posts `{request_text, entry_stage}` and navigates to `/runs/<new id>`;
    - shows a 409 detail;
    - is visible only for `DONE` or `FAILED` runs.
- [ ] **Step 2: Run** `cd web && npx ng test --watch=false`. Expected: FAIL.
- [ ] **Step 3: Implement.** The mailbox list reloads on each run event.
- [ ] **Step 4: Run** `npx ng test --watch=false && npx ng build`. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: mailbox and follow-up jobs in the UI`.

### Task 8: Acceptance on Gitea, docs

**Files:**
- Create: `tests/e2e/test_follow_up_e2e.py` (markers `gitea`)
- Modify:
  - `docs/architecture.md`: §7 as built, §8 `message`, `job.pr_title` and `pr_section`, §9 the new internal routes,
    §17 the decision lines;
  - `docs/roadmap.md`: the M9 status;
  - `docs/dev-setup.md` §5: mailbox and follow-up with `curl` and the UI;
  - `CLAUDE.md` commands.
- Test: `tests/e2e/test_follow_up_e2e.py`

**Interfaces:**
- Consumes: everything above.
- [ ] **Step 1: Write the test** (as `test_gitea_e2e.py`: dummy stages, scripted gates, `run_inline` in a thread, the
  public API for decisions and messages):
  1. **Job 1** (standard autonomy): approve the plan and the pre-PR → `DONE`, PR open.
  2. **Job 2** (`POST /api/work-items/{id}/jobs`, "add a farewell endpoint"): approve its plan.
  3. While job 2 waits at the pre-PR approval, post `info` "please keep the README short" and an `instruction`
     "rename the dummy file". Approve the pre-PR request.
     - The `instruction` re-enters Implement. Pre-PR is asked again because the content changed; approve it.
  4. **Checks:**
     - one PR on Gitea (the same number as job 1);
     - its body has `# Job 1 (initial)`, `# Job 2 (follow_up)` and `please keep the README short` under
       `## Notes from humans`;
     - both messages are `applied`;
     - the remote branch has 2 commits after `main`.
  5. **Cleanup:** close the PR and delete the branch.
- [ ] **Step 2: Run** `SDLC_GITEA_TESTS=1 uv run pytest -m gitea -q -s`. Expected: PASS. Record the PR URL in the
  ledger.
- [ ] **Step 3: Docs** as listed.
- [ ] **Step 4: Run** `uv run pytest -q`, `uv run ruff check . && uv run ruff format --check . && uv run mypy app`,
  `cd web && npx ng test --watch=false && npx ng build && npm run e2e`, and `SDLC_DOCKER_TESTS=1 SDLC_GITEA_TESTS=1
  uv run pytest -m docker -q`. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: follow-up jobs and mailbox end to end on Gitea; docs for M9`.
