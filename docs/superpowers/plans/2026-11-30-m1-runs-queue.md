# M1 — Runs, State Machine, Queue Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A run created through the public API is claimed from a Postgres queue, executed by an in-process worker
through dummy stages, and ends `DONE`, with all state in the database.

**Architecture:** Pure state definitions (`app/core/states.py`) hold the enums and the transition table. One service
(`app/core/runs.py::RunService`) performs every status change, records stage results and writes audit events. The queue
(`app/core/queue.py`) claims runs with `FOR UPDATE SKIP LOCKED` and recovers interrupted runs. The worker
(`app/worker/`) knows only the `ControlPlaneClient` protocol and never imports database code. On the control-plane
side, the in-process client, `InProcessLauncher` and `Dispatcher` live in `app/launcher/`. A background thread starts
the dispatcher from the FastAPI lifespan.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy 2.1 (sync, psycopg 3), Alembic, pydantic v2, pytest. No new
dependencies.

**Spec:** `docs/roadmap.md` (M1), `docs/architecture.md` §2, §6–§11, `CLAUDE.md`.

## Global Constraints

- No new dependencies; logging uses stdlib `logging` (structlog is not added in M1).
- `mypy --strict` on `app/`; ruff clean; line length 120.
- **The worker never touches the database.** No module under `app/worker/` except `main.py` may import
  `sqlalchemy`, `app.db`, `app.core.runs`, `app.core.queue`, `app.launcher` or `app.api`. A test enforces this
  (Task 5).
- Every run status change goes through `RunService.transition()`; nothing else assigns `Run.status`, except
  `create_run`, which sets the initial `QUEUED`.
- Services flush and never commit. Callers own the transaction through `session_scope()` (Task 2) or the API session
  dependency.
- Timestamps are timezone-aware UTC (`DateTime(timezone=True)`, `app.core.clock.utcnow()`).
- Postgres is the app database; SQLite only in unit tests. Postgres tests carry `@pytest.mark.postgres` and use an
  isolated schema (Task 2 fixture), never the dev data.
- The control plane binds to `127.0.0.1`; the public API lives under `/api`.
- Branch `m1-runs-queue`; one commit per task at least.

## Design decisions this plan makes (spec is silent)

1. Transition table (architecture §10 names the states, not the edges). `TERMINAL = {DONE, FAILED, CANCELLED, INTERRUPTED}`.
   `ACTIVE = {RUNNING, AWAITING_APPROVAL, AWAITING_INPUT, ESCALATED, PAUSED}` (a live worker owns the branch).
   ```
   QUEUED            -> RUNNING, CANCELLED
   RUNNING           -> AWAITING_APPROVAL, AWAITING_INPUT, ESCALATED, PAUSED, PR_OPEN, DONE, FAILED, CANCELLED, INTERRUPTED
   AWAITING_APPROVAL -> RUNNING, PARKED, CANCELLED, INTERRUPTED
   AWAITING_INPUT    -> RUNNING, PARKED, CANCELLED, INTERRUPTED
   ESCALATED         -> RUNNING, FAILED, CANCELLED, INTERRUPTED
   PAUSED            -> RUNNING, CANCELLED, INTERRUPTED
   PARKED            -> CANCELLED
   PR_OPEN           -> DONE
   ```
   `RUNNING -> DONE` exists for runs that end without a PR (M1 dummy runs). A restart of an `INTERRUPTED`/`PARKED` run
   is a new run row of the same job (later milestone).
2. **Lost heartbeat goes to `INTERRUPTED`**, following §10. §11 says `FAILED`; §10 is the state definition. Update §11
   in Task 7.
3. **Startup recovery:** every run in `ACTIVE` becomes `INTERRUPTED`. In-process workers die with the process; `QUEUED`
   runs stay queued.
4. The worker reports the end of a run with `finish_run(run_id, DONE | FAILED, error)`. Add
   `POST /internal/runs/{id}/finish` to architecture §9 in Task 7.
5. `work_item.base_branch` is new (the branch the run starts from). `work_item.branch` (the run branch) stays
   nullable until M2.
6. Status-like columns are `String(32)` validated by Python `StrEnum`s, not database enums (simpler migrations).
7. `job.status` mirrors the status of its latest run; `RunService.transition` updates it.
8. Audit actors: the API uses `settings.local_user`, worker calls use `"worker"`, dispatcher and recovery use
   `"system"`.
9. The queue enforces one active run per work item. The claim skips a `QUEUED` run whose work item already has an
   `ACTIVE` run.
10. `log()` on the in-process client writes to the stdlib logger `app.worker.run`; the `log_line` table comes in M7.

## Review Focus

1. **A worker crashing outside the pipeline's own error handling** (an exception from the worker function or from a
   client call) must leave the run `FAILED` with the error text, not stuck in `RUNNING`. Test:
   `test_launcher_marks_crashed_worker_failed` (Task 6).
2. **An illegal transition** (e.g. `finish_run` on a run already `CANCELLED`, or `DONE -> RUNNING`) raises
   `InvalidTransition` and changes nothing in the DB (status, job status, audit). Test: `test_invalid_transition_changes_nothing`
   (Task 3).
3. **Concurrent claims:** two sessions claiming at the same time on Postgres never get the same run. Test:
   `test_skip_locked_concurrent_claims` (Task 4, postgres).
4. **Database down when the app starts:** `/healthz` still answers 200 inside the lifespan, and the dispatcher keeps
   retrying instead of killing the app. Test: `test_lifespan_with_database_down_still_serves_healthz` (Task 7).
5. **Hostile or invalid API input:** a branch starting with `-` (later passed to git), an unknown repository id, a
   duplicate repository URL and an unknown status filter give 422/404/409/422, not 500. Tests in Task 7.

---

### Task 1: States and transition table

**Files:**
- Create: `app/core/states.py`, `app/core/clock.py`
- Test: `tests/core/test_states.py`

**Interfaces:**
- Produces:
  - `class RunStatus(StrEnum)` with members `QUEUED RUNNING AWAITING_APPROVAL AWAITING_INPUT ESCALATED PAUSED PARKED PR_OPEN DONE FAILED CANCELLED INTERRUPTED`.
    Each value equals its name.
  - `class Stage(StrEnum)` with members `PLAN="plan" TESTS="tests" IMPLEMENT="implement" BUILD="build" STYLE="style" COVERAGE="coverage" REVIEW="review" SONAR="sonar" PR="pr"`.
  - `class StageStatus(StrEnum)`: `RUNNING="running" PASSED="passed" FAILED="failed"`.
  - `class JobKind(StrEnum)`: `INITIAL="initial" FOLLOW_UP="follow_up" CHANGE_REQUEST="change_request"`.
  - `PIPELINE: tuple[Stage, ...]` (the order above). `ACTIVE`, `TERMINAL: frozenset[RunStatus]` and
    `TRANSITIONS: Mapping[RunStatus, frozenset[RunStatus]]`, exactly as in design decision 1.
  - `class InvalidTransition(Exception)` with attributes `current: RunStatus`, `target: RunStatus`.
  - `def check_transition(current: RunStatus, target: RunStatus) -> None` raises `InvalidTransition`.
  - `def stages_from(entry: Stage) -> tuple[Stage, ...]`.
  - `app/core/clock.py`: `def utcnow() -> datetime` (aware UTC).

- [ ] **Step 1: Write the failing tests**

```python
def test_every_status_has_a_row():           assert set(TRANSITIONS) == set(RunStatus) - TERMINAL
def test_terminal_states_have_no_exit():     # for s in TERMINAL, for t in RunStatus: check_transition(s, t) raises
def test_happy_path_is_allowed():            # QUEUED->RUNNING, RUNNING->PR_OPEN, PR_OPEN->DONE, RUNNING->DONE
def test_queued_cannot_jump_to_done():       # pytest.raises(InvalidTransition) and exc.current/target set
def test_active_and_terminal_are_disjoint(): assert not (ACTIVE & TERMINAL) and RunStatus.QUEUED not in ACTIVE | TERMINAL
def test_stages_from_implement():            assert stages_from(Stage.IMPLEMENT)[0] == Stage.IMPLEMENT and len(...) == 7
def test_pipeline_order():                   assert PIPELINE[0] == Stage.PLAN and PIPELINE[-1] == Stage.PR and len(PIPELINE) == 9
def test_utcnow_is_aware():                  assert utcnow().tzinfo is not None
```

- [ ] **Step 2: Run** `uv run pytest tests/core/test_states.py -v`. Expected: FAIL (`ModuleNotFoundError: app.core.states`).
- [ ] **Step 3: Implement** `app/core/states.py` and `app/core/clock.py` with the interfaces above.
- [ ] **Step 4: Run** `uv run pytest tests/core/test_states.py -v`. Expected: 8 passed.
- [ ] **Step 5: Commit** `feat: run states, stages and transition table`.

---

### Task 2: Models, migration 0002, sessions, test fixtures

**Files:**
- Create: `app/db/models.py`, `app/db/session.py`, `app/db/migrations/versions/0002_runs_jobs_audit.py` (autogenerated, then reviewed), `tests/conftest.py`
- Modify: `tests/db/test_migrations.py` (replace the literal `"0001"` with the script head)
- Test: `tests/db/test_models.py`

**Interfaces:**
- Consumes: `Base` (`app/db/base.py`), enums from Task 1.
- Produces:
  - Models (all `id: Mapped[int]` integer primary keys, `created_at` aware UTC where listed):
    - `Repository`: `name String(200)`, `url String(1000) unique`, `stack String(32) default "java"`, `build_tool String(16) | None`, `config JSON default {}`, `autonomy_level String(16) default "supervised"`, `created_at`.
    - `WorkItem`: `repository_id FK`, `base_branch String(255)`, `branch String(255) | None`, `pr_id String(64) | None`, `status String(32) default "open"`, `created_at`.
    - `Job`: `work_item_id FK`, `kind String(32)`, `request_text Text`, `entry_stage String(32)`, `status String(32)`, `budgets JSON | None`, `created_at`.
    - `Run`: `job_id FK`, `status String(32)`, `current_stage String(32) | None`, `worker_token_hash String(128) | None`, `heartbeat_at | None`, `error Text | None`, `created_at`, `started_at | None`, `ended_at | None`. Index `ix_run_status_created_at` on `(status, created_at)`.
    - `StageResult`: `run_id FK`, `stage String(32)`, `attempt int`, `status String(32)`, `checkpoint_sha String(64) | None`, `summary Text | None`, `started_at`, `ended_at | None`. Unique `(run_id, stage, attempt)`.
    - `GateResult`: `stage_result_id FK`, `gate String(64)`, `passed bool`, `summary Text`, `report_ref String(500) | None`.
    - `Artifact`: `run_id FK`, `name String(255)`, `version int`, `storage_ref String(1000)`, `sha256 String(64)`, `created_at`. Unique `(run_id, name, version)`.
    - `AuditEvent`: `actor String(100)`, `action String(100)`, `target String(200)`, `payload JSON default {}`, `ts`.
    - Relationships: `Run.job`, `Job.work_item`, `WorkItem.repository`, `Run.stage_results` (ordered by `id`).
  - `app/db/session.py`: `make_engine(url: str) -> Engine`, `make_session_factory(engine: Engine) -> sessionmaker[Session]`
    (`expire_on_commit=False`), and `@contextmanager session_scope(factory) -> Iterator[Session]`, which commits on
    success and rolls back and re-raises on error.
  - `tests/conftest.py` fixtures: `sqlite_url(tmp_path) -> str` (migrated with Alembic to head), `session_factory(sqlite_url) -> sessionmaker[Session]`,
    and `pg_url -> str`. `pg_url` skips without `SDLC_TEST_DATABASE_URL`. Otherwise it creates the schema
    `t_<uuid hex[:12]>`, yields the URL with `?options=-csearch_path%3D<schema>` (append with `&` if the URL already
    has a query), migrates it to head, and drops the schema with `CASCADE` afterwards.

- [ ] **Step 1: Write the failing tests** in `tests/db/test_models.py`:

```python
def test_migration_matches_models(sqlite_url):   # alembic.autogenerate.compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
def test_create_full_chain(session_factory):      # repo -> work_item -> job -> run -> stage_result -> gate_result, artifact, audit_event; reload; run.job.work_item.repository.url matches
def test_repository_url_unique(session_factory):  # second Repository with same url -> IntegrityError on flush
def test_session_scope_rolls_back(session_factory):  # raise inside scope -> row not persisted, exception re-raised
@pytest.mark.postgres
def test_migration_matches_models_postgres(pg_url):  # same as the first test, on Postgres
```
  Update `tests/db/test_migrations.py`: compare against
  `ScriptDirectory.from_config(_cfg()).get_current_head()` instead of `"0001"`.

- [ ] **Step 2: Run** `uv run pytest tests/db -v`. Expected: FAIL (`ModuleNotFoundError: app.db.models`).
- [ ] **Step 3: Implement** `app/db/models.py` and `app/db/session.py`, and import `app.db.models` in
  `app/db/migrations/env.py` so autogenerate sees the models.
- [ ] **Step 4: Generate the migration** against a throw-away SQLite DB:
  `SDLC_DATABASE_URL=sqlite:///$SCRATCH/gen.db uv run alembic upgrade head && SDLC_DATABASE_URL=sqlite:///$SCRATCH/gen.db uv run alembic revision --autogenerate --rev-id 0002 -m "runs jobs audit"`,
  then rename the file to `0002_runs_jobs_audit.py` and review it. Expected: 8 `create_table` calls plus the index,
  with constraint names from the naming convention, and a `downgrade` that drops them in reverse order.
- [ ] **Step 5: Run** `uv run pytest tests/db -v`, then
  `SDLC_TEST_DATABASE_URL=postgresql+psycopg://sdlc:sdlc@localhost:5432/sdlc uv run pytest -m postgres -v`.
  Expected: all pass, and the Postgres drift test passes.
- [ ] **Step 6: Commit** `feat: data model and migration 0002`.

---

### Task 3: RunService — creation, transitions, stages, heartbeat, audit

**Files:**
- Create: `app/core/runs.py`
- Test: `tests/core/test_runs.py`

**Interfaces:**
- Consumes: models and `session_factory` fixture (Task 2), states (Task 1).
- Produces: `class RunService` with:
  - `__init__(self, session: Session, clock: Callable[[], datetime] = utcnow)`
  - `create_repository(self, *, name: str, url: str, stack: str, build_tool: str | None, autonomy_level: str, config: dict[str, Any], actor: str) -> Repository`
    raises `DuplicateRepository` (subclass of `Exception`) when the URL exists (check before insert).
  - `create_run(self, *, repository_id: int, base_branch: str, request_text: str, actor: str) -> Run`. Creates a
    `WorkItem`, then a `Job` (`kind=initial`, `entry_stage=plan`, `status=QUEUED`), then a `Run(status=QUEUED)`, plus
    the audit event `run.created`. Raises `NotFound` for an unknown repository.
  - `get_run(self, run_id: int, *, lock: bool = False) -> Run` raises `NotFound`; `lock=True` uses `with_for_update()`.
  - `transition(self, run_id: int, target: RunStatus, *, actor: str, error: str | None = None) -> Run`. It locks the
    row and calls `check_transition`. On the first `RUNNING` it sets `started_at`; on a `TERMINAL` target it sets
    `ended_at` and clears `current_stage`. It sets `error` when given, mirrors `job.status`, and writes the audit event
    `run.transition` with payload `{"from": ..., "to": ...}`.
  - `start_stage(self, run_id: int, stage: Stage) -> StageResult`. The run must be `RUNNING`, otherwise
    `InvalidTransition(current, RUNNING)`. Attempt = previous attempts of that stage + 1; sets `run.current_stage`.
  - `finish_stage(self, run_id: int, stage: Stage, *, passed: bool, summary: str | None, checkpoint_sha: str | None) -> StageResult`.
    It updates the latest `running` result of that stage and raises `ValueError` if there is none.
  - `heartbeat(self, run_id: int) -> None` sets `heartbeat_at = clock()`.
  - `NotFound`, `DuplicateRepository` exceptions defined in this module.

- [ ] **Step 1: Write the failing tests** (helper `svc(session)` builds a service with a fixed clock):

```python
def test_create_run_queues_with_job_and_work_item(...):  # run.status == QUEUED, job.kind == "initial", job.entry_stage == "plan", work_item.base_branch == "main"; one audit "run.created" with actor "me"
def test_create_run_unknown_repository(...):            # raises NotFound
def test_duplicate_repository_url(...):                 # raises DuplicateRepository
def test_transition_sets_timestamps_and_job_status(...):# QUEUED->RUNNING sets started_at; RUNNING->DONE sets ended_at, current_stage None, job.status == "DONE"
def test_transition_writes_audit(...):                  # audit payload == {"from": "QUEUED", "to": "RUNNING"}, actor as given
def test_invalid_transition_changes_nothing(...):       # CANCELLED run: transition(DONE) raises InvalidTransition; then flush; status still CANCELLED, job.status unchanged, audit count unchanged
def test_stage_attempts_increment(...):                 # start/finish build twice -> attempts 1 and 2; second has passed status per arg
def test_start_stage_requires_running(...):             # QUEUED run -> InvalidTransition
def test_finish_stage_without_start(...):               # ValueError
def test_heartbeat_sets_time(...):                      # heartbeat_at == fixed clock value
```

- [ ] **Step 2: Run** `uv run pytest tests/core/test_runs.py -v`. Expected: FAIL (`ModuleNotFoundError: app.core.runs`).
- [ ] **Step 3: Implement** `app/core/runs.py`. Check before mutating, so a raise leaves the session clean.
- [ ] **Step 4: Run** `uv run pytest tests/core/test_runs.py -v`. Expected: 10 passed.
- [ ] **Step 5: Commit** `feat: RunService with validated transitions and audit`.

---

### Task 4: Queue and recovery

**Files:**
- Create: `app/core/queue.py`
- Test: `tests/core/test_queue.py`

**Interfaces:**
- Consumes: `RunService` (Task 3), `ACTIVE` (Task 1), `pg_url` fixture (Task 2).
- Produces:
  - `claim_next_run(session: Session, *, clock: Callable[[], datetime] = utcnow) -> Run | None`. Selects the oldest
    `QUEUED` run (`ORDER BY created_at, id`) with `with_for_update(skip_locked=True)`, skipping runs whose work item
    has an `ACTIVE` run. It then calls `RunService.transition(..., RUNNING, actor="system")`, sets
    `heartbeat_at = clock()` and flushes.
  - `claim_run(session: Session, run_id: int, *, clock=utcnow) -> Run`. Claims that specific run. Raises
    `InvalidTransition` if the run is not `QUEUED`.
  - `recover_on_startup(session: Session) -> list[int]`. Every `ACTIVE` run goes to `INTERRUPTED` with
    `error="control plane restarted"`. Returns the ids.
  - `recover_stale(session: Session, *, now: datetime, stale_after: timedelta) -> list[int]`. `ACTIVE` runs whose
    `heartbeat_at` (or `started_at` when null) is older than `now - stale_after` go to `INTERRUPTED` with
    `error="heartbeat lost"`.

- [ ] **Step 1: Write the failing tests**

```python
def test_claim_oldest_first(...):                       # two queued runs -> first claim returns the older; status RUNNING, heartbeat_at set
def test_claim_empty_queue_returns_none(...):
def test_claim_skips_work_item_with_active_run(...):    # second job+run on same work item while first RUNNING -> claim_next_run returns None
def test_claim_run_specific_and_not_queued(...):        # claim_run on QUEUED ok; again -> InvalidTransition
def test_recover_on_startup_interrupts_active_only(...):# RUNNING and ESCALATED -> INTERRUPTED; QUEUED and DONE untouched
def test_recover_stale(...):                            # heartbeat 10 min old with stale_after=5 min -> INTERRUPTED "heartbeat lost"; fresh one untouched
@pytest.mark.postgres
def test_skip_locked_concurrent_claims(pg_url):         # two runs queued; session A claims (no commit), session B claims -> different run ids; B claims again -> None
```

- [ ] **Step 2: Run** `uv run pytest tests/core/test_queue.py -v`. Expected: FAIL (`ModuleNotFoundError`).
- [ ] **Step 3: Implement** `app/core/queue.py`.
- [ ] **Step 4: Run** `uv run pytest tests/core/test_queue.py -v` and the `-m postgres` command. Expected: all pass.
- [ ] **Step 5: Commit** `feat: SKIP LOCKED run queue and recovery`.

---

### Task 5: Worker — ControlPlaneClient protocol and dummy pipeline

**Files:**
- Create: `app/worker/client.py`, `app/worker/pipeline.py`
- Test: `tests/worker/__init__.py`, `tests/worker/fakes.py`, `tests/worker/test_pipeline.py`, `tests/test_architecture.py`

**Interfaces:**
- Consumes: `Stage`, `RunStatus`, `stages_from` (Task 1) — nothing else from `app`.
- Produces:
  - `@dataclass(frozen=True) JobSpec`: `run_id: int`, `job_id: int`, `work_item_id: int`, `repository_url: str`,
    `base_branch: str`, `request_text: str`, `entry_stage: Stage`, `config: Mapping[str, Any]`.
  - `@dataclass(frozen=True) StageReport`: `stage: Stage`, `passed: bool`, `summary: str | None = None`, `checkpoint_sha: str | None = None`.
  - `class ControlPlaneClient(Protocol)`: `get_job(run_id) -> JobSpec`; `stage_started(run_id, stage) -> None`;
    `stage_finished(run_id, report: StageReport) -> None`; `log(run_id, stage: Stage | None, level: str, text: str) -> None`;
    `heartbeat(run_id) -> None`; `finish_run(run_id, status: RunStatus, error: str | None = None) -> None`.
  - `StageHandler = Callable[[JobSpec, Stage, ControlPlaneClient], StageReport]`.
  - `def dummy_stage(job: JobSpec, stage: Stage, client: ControlPlaneClient) -> StageReport`. Logs
    `"dummy stage <stage>"` at `info` and returns `passed=True`.
  - `def run_worker(run_id: int, client: ControlPlaneClient, handlers: Mapping[Stage, StageHandler] | None = None) -> RunStatus`.
    Order: get the job, then for each stage of `stages_from(entry_stage)`: heartbeat, `stage_started`, handler (default
    `dummy_stage`), `stage_finished`. A handler exception becomes `StageReport(passed=False, summary="<ExcType>: <msg>")`.
    The first failed stage ends the run with `finish_run(FAILED, error=summary)`, which returns `FAILED`. If every
    stage passes, the worker calls `finish_run(DONE)` and returns `DONE`. Client exceptions propagate.
  - `tests/worker/fakes.py::RecordingClient` records calls as `(method, args)` tuples. It is test-only code.

- [ ] **Step 1: Write the failing tests**

```python
def test_runs_all_stages_and_finishes_done():      # calls: get_job, then per stage heartbeat/stage_started/log/stage_finished (9x), finish_run(DONE); returns DONE
def test_entry_stage_skips_earlier_stages():       # entry_stage=IMPLEMENT -> first stage_started is IMPLEMENT, 7 stages
def test_handler_exception_fails_run():            # handler for BUILD raises ValueError("boom") -> stage_finished(passed=False, summary "ValueError: boom"); no later stage; finish_run(FAILED, "ValueError: boom")
def test_failed_report_stops_pipeline():           # handler returns passed=False -> FAILED, no later stages
# tests/test_architecture.py
def test_worker_does_not_import_db_code():         # ast-parse every app/worker/*.py except main.py; no import starting with sqlalchemy, app.db, app.core.runs, app.core.queue, app.launcher, app.api
```

- [ ] **Step 2: Run** `uv run pytest tests/worker tests/test_architecture.py -v`. Expected: FAIL (`ModuleNotFoundError: app.worker.client`).
- [ ] **Step 3: Implement** `app/worker/client.py` and `app/worker/pipeline.py`.
- [ ] **Step 4: Run** the same command. Expected: 5 passed.
- [ ] **Step 5: Commit** `feat: worker pipeline with dummy stages behind ControlPlaneClient`.

---

### Task 6: In-process client, launcher, dispatcher, worker CLI

**Files:**
- Create: `app/launcher/base.py`, `app/launcher/inprocess_client.py`, `app/launcher/inprocess.py`, `app/launcher/dispatcher.py`, `app/worker/main.py`
- Modify: `app/core/settings.py`, `tests/core/test_settings.py`
- Test: `tests/launcher/__init__.py`, `tests/launcher/test_inprocess.py`, `tests/launcher/test_dispatcher.py`, `tests/worker/test_main.py`

**Interfaces:**
- Consumes: `RunService`, queue functions, `session_scope`, `run_worker`, `ControlPlaneClient`.
- Produces:
  - Settings (new, with defaults): `dispatcher_enabled: bool = True`, `dispatch_interval_s: float = 1.0`,
    `max_parallel_runs: int = 2`, `heartbeat_timeout_s: int = 300`.
  - `class RunLauncher(Protocol)`: `has_capacity() -> bool`; `launch(run_id: int) -> None`; `shutdown(wait: bool) -> None`.
  - `class InProcessControlPlaneClient` implements `ControlPlaneClient`. Each call runs in its own
    `session_scope(factory)` with `RunService`, actor `"worker"`. `get_job` builds `JobSpec` from the run, job, work
    item and repository; `finish_run` calls `transition`; `log` writes to logger `app.worker.run` with the run id and
    stage.
  - `WorkerFn = Callable[[int, ControlPlaneClient], RunStatus]`.
  - `class InProcessLauncher(session_factory, *, max_parallel: int, worker_fn: WorkerFn = run_worker)`. Uses a
    `ThreadPoolExecutor(max_parallel)` and counts in-flight runs. If a future raises, the done-callback logs it and
    moves the run to `FAILED` with `error="<ExcType>: <msg>"` unless the run is already terminal. Any error in the
    callback itself is logged, never raised.
  - `def run_inline(run_id: int, session_factory, worker_fn: WorkerFn = run_worker) -> RunStatus`. Calls `claim_run`
    in its own scope, then `worker_fn` with an in-process client in the current thread, and returns the run's final
    status read from the DB.
  - `class Dispatcher(session_factory, launcher: RunLauncher, *, interval_s: float, heartbeat_timeout_s: int, clock=utcnow)`:
    - `tick() -> int | None`: runs `recover_stale` first, then, if the launcher has capacity, `claim_next_run` and a
      commit, then `launch(id)`. If `launch` raises, the run goes to `FAILED`.
    - `start()`: a daemon thread whose first successful iteration runs `recover_on_startup`, then loops on `tick`.
      Exceptions (e.g. DB down) are logged and retried after `interval_s`.
    - `stop(timeout: float = 5.0)`.
  - `app/worker/main.py`: `main(argv: list[str] | None = None) -> int`. Parses `--run-id`, builds a session factory
    from `get_settings().database_url`, calls `run_inline`, and returns `0` for `DONE`, `1` otherwise. Run with
    `if __name__ == "__main__": raise SystemExit(main())`.

- [ ] **Step 1: Write the failing tests**

```python
# test_inprocess.py
def test_inline_run_reaches_done(session_factory):           # run_inline -> DONE; 9 stage_results all "passed"; run.current_stage None; job.status "DONE"
def test_launcher_runs_in_thread(session_factory):           # launch(id) after claim; shutdown(wait=True); run DONE
def test_launcher_marks_crashed_worker_failed(session_factory):  # worker_fn raises RuntimeError("kaboom") -> run FAILED, error "RuntimeError: kaboom"
def test_launcher_capacity(session_factory):                 # max_parallel=1, worker_fn blocks on threading.Event -> has_capacity() False until released
def test_client_finish_on_cancelled_run_raises(session_factory): # run CANCELLED -> client.finish_run(DONE) raises InvalidTransition; status stays CANCELLED
# test_dispatcher.py
def test_tick_claims_and_launches(session_factory):          # fake launcher records ids; tick() returns the run id; run RUNNING
def test_tick_respects_capacity(session_factory):            # fake launcher has_capacity False -> tick() None, run still QUEUED
def test_tick_marks_run_failed_when_launch_raises(session_factory)
def test_start_recovers_then_dispatches(session_factory):    # pre-existing RUNNING run -> INTERRUPTED; queued run -> launched; stop()
# test_main.py
def test_main_runs_queued_run(sqlite_url, monkeypatch):      # SDLC_DATABASE_URL=sqlite_url, get_settings.cache_clear(); main(["--run-id", str(id)]) == 0; run DONE
# test_settings.py: defaults of the four new settings
```

- [ ] **Step 2: Run** `uv run pytest tests/launcher tests/worker/test_main.py tests/core/test_settings.py -v`. Expected: FAIL (`ModuleNotFoundError`).
- [ ] **Step 3: Implement** the files above.
- [ ] **Step 4: Run** the same command. Expected: all pass, with no thread left running (each test stops its
  dispatcher and shuts down its launcher).
- [ ] **Step 5: Commit** `feat: in-process launcher, dispatcher and worker CLI`.

---

### Task 7: Public API, lifespan wiring, end-to-end, docs

**Files:**
- Create: `app/api/deps.py`, `app/api/schemas.py`, `app/api/routes/__init__.py`, `app/api/routes/repositories.py`, `app/api/routes/runs.py`
- Modify: `app/api/main.py`, `CLAUDE.md`, `docs/architecture.md` (§9 finish call, §11 lost heartbeat, §8 `work_item.base_branch`, decision log)
- Test: `tests/api/test_repositories.py`, `tests/api/test_runs.py`, `tests/api/test_e2e.py`, `tests/api/test_health.py`

**Interfaces:**
- Consumes: everything above.
- Produces:
  - `create_app(settings: Settings | None = None, session_factory: sessionmaker[Session] | None = None) -> FastAPI`.
    Stores `settings` and `session_factory` on `app.state`. Building the factory never connects. The lifespan starts
    `InProcessLauncher` and `Dispatcher` when `settings.dispatcher_enabled`, and stops them on shutdown
    (`launcher.shutdown(wait=False)`). `app = create_app()` stays.
  - `deps.get_session` yields a session from `app.state.session_factory`: commit on success, rollback on error.
    `deps.get_settings_dep` returns `app.state.settings`.
  - Schemas (pydantic v2):
    - `RepositoryCreate`: `name` (1–200), `url` (1–1000), `stack: Literal["java"] = "java"`,
      `build_tool: Literal["gradle","maven"] | None = None`,
      `autonomy_level: Literal["supervised","standard","autonomous"] = "supervised"`, `config: dict[str, Any] = {}`.
    - `RepositoryOut`.
    - `RunCreate`: `repository_id: int`, `base_branch: str = "main"` with pattern `^(?!-)[A-Za-z0-9._/-]{1,255}$`,
      `request_text` (1–20000).
    - `StageOut`: `stage, attempt, status, summary, checkpoint_sha, started_at, ended_at`.
    - `RunOut`: `id, job_id, work_item_id, repository_id, status, current_stage, error, created_at, started_at, ended_at, stages: list[StageOut]`.
  - Routes:
    - `POST /api/repositories` returns 201 `RepositoryOut`, or 409 on a duplicate URL.
    - `POST /api/runs` returns 201 `RunOut` (status `QUEUED`), or 404 for an unknown repository.
    - `GET /api/runs/{id}` returns `RunOut`, or 404.
    - `GET /api/runs?status=&limit=` returns `list[RunOut]`, newest first. `limit` is 1–200, default 50, and `status`
      must be a `RunStatus` (otherwise 422).
    - The actor is `settings.local_user`.

- [ ] **Step 1: Write the failing tests.** Client fixture:
  `with TestClient(create_app(Settings(database_url=sqlite_url, dispatcher_enabled=False), session_factory)) as c`.

```python
# test_repositories.py
def test_create_repository_201(...)            # body echoes name/url, stack "java", autonomy "supervised"
def test_duplicate_repository_409(...)
def test_repository_validation_422(...)        # empty url; build_tool "ant"
# test_runs.py
def test_create_run_queued(...)                # 201, status "QUEUED", stages []
def test_create_run_unknown_repo_404(...)
def test_create_run_rejects_option_like_branch(...)  # base_branch "-x" and "a b" -> 422
def test_get_run_404(...)
def test_list_runs_filter_and_order(...)       # 3 runs, one moved to RUNNING via RunService; ?status=QUEUED -> 2, newest first; ?status=NOPE -> 422; ?limit=0 -> 422
# test_e2e.py
def test_run_goes_to_done_through_dispatcher(sqlite_url):  # dispatcher_enabled=True, dispatch_interval_s=0.05; POST repo, POST run; poll GET /api/runs/{id} up to 10 s -> "DONE", 9 stages "passed"; audit actions == ["run.created", "run.transition", "run.transition"], payload "to" values RUNNING then DONE
@pytest.mark.postgres
def test_run_goes_to_done_postgres(pg_url):                 # same flow on Postgres
# test_health.py (add)
def test_lifespan_with_database_down_still_serves_healthz():  # Settings(database_url="postgresql+psycopg://x:y@127.0.0.1:1/none", dispatch_interval_s=0.05); with TestClient(...) as c: c.get("/healthz") == 200; exit cleanly
```

- [ ] **Step 2: Run** `uv run pytest tests/api -v`. Expected: FAIL (routes missing: 404 on `/api/...`; `create_app` signature).
- [ ] **Step 3: Implement** deps, schemas, routes and the `create_app` wiring.
- [ ] **Step 4: Run** `uv run pytest -v` and the `-m postgres` command. Expected: all pass. Also run a manual
  check: `uv run alembic upgrade head`; start uvicorn on `127.0.0.1:8100`; `curl -X POST` a repository and a run; GET
  the run and see `DONE`.
- [ ] **Step 5: Docs.**
  - `CLAUDE.md` Commands: drop "worker entry point (M1)" from "Not yet built", and add
    `curl -X POST localhost:8100/api/runs …` as the smoke test.
  - `docs/architecture.md`:
    - §9: add `POST /internal/runs/{id}/finish` (run outcome).
    - §11: lost heartbeat goes to `INTERRUPTED`.
    - §8: add `base_branch` to `work_item`.
    - §17: one line for decisions 1–4.
- [ ] **Step 6: Lint and commit.** Run `uv run ruff check . && uv run ruff format --check . && uv run mypy app`.
  Expected: clean. Commit `feat: public runs API with dispatcher lifecycle`, then `docs: M1 state machine decisions`.
