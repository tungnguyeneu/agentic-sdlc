# Control plane / worker split (sub-project A) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn `app/` into a uv workspace of four packages (`contract`, `control-plane`, `worker-core`,
`worker-java`) where the control plane and the worker share only the contract, workers always run as separate
processes (`local` or `docker`, chosen per run), and agent prompts are files.

**Architecture:** Code moves package by package with a scripted import rewrite, keeping the suite green after every
task. The in-process client becomes the control plane's `WorkerApi` behind the internal HTTP API; tests that need
both sides move to a root `tests/integration/` that runs the worker against the app over HTTP. Prompts move from
Python f-strings to `prompts/common/<step>/` and `packages/worker-java/prompts/<step>/`.

**Tech Stack:** Python 3.12, uv workspace, FastAPI, SQLAlchemy 2 + Alembic, pydantic v2, httpx, pytest, ruff, mypy
strict, OpenHands SDK 1.65, Docker.

**Spec:** `docs/superpowers/specs/2026-12-01-control-plane-worker-split-design.md`

## Global Constraints

- Packages and import names: `packages/contract` → `sdlc_contract`, `packages/control-plane` → `sdlc_control_plane`,
  `packages/worker-core` → `sdlc_worker`, `packages/worker-java` → `sdlc_worker_java`; src layout
  (`packages/<name>/src/<import name>/`), tests in `packages/<name>/tests/`.
- Dependency rules: `sdlc_contract` imports nothing from this repo (pydantic only); `sdlc_control_plane` imports
  only `sdlc_contract`; `sdlc_worker` imports only `sdlc_contract`; `sdlc_worker_java` imports `sdlc_worker` and
  `sdlc_contract`. `sdlc_worker` never imports a stack package.
- Stack discovery: entry-point group `agentic_sdlc.stacks`, entry `java = "sdlc_worker_java:JavaPack"`.
- Worker CLI: `sdlc-worker --run-id N --control-plane <url> --token-file <path>`.
- Internal API prefix `/internal/v1/runs/{run_id}`; header `X-SDLC-Contract: 1`; unsupported major → `426`.
- `run.launcher` ∈ {`local`, `docker`}; migration `0007`; existing rows `docker`. Settings `SDLC_LAUNCHER`
  (default `local`) and `SDLC_LAUNCHERS` (default `local,docker`); unknown or disabled value → `422`.
- Docker image per stack: `agentic-sdlc-worker-{stack}:{worker_image_tag}`; control plane image
  `agentic-sdlc-control-plane:<tag>` has no JDK and no worker code.
- Prompts: steps `plan`, `tests`, `implement`, `review`, `triage`; files `profile.yaml`, `system.md`, `task.md`,
  `rules/*.md`; order `prompts/common/<step>/` then `packages/worker-<stack>/prompts/<step>/`; only `task.md` is a
  `string.Template`.
- Secrets reach workers only as file paths; never environment values, logs or prompts. Bind to `127.0.0.1`.
- No new runtime dependency. The workspace packages need a build backend: `uv_build` (approval asked at the
  plan handoff).
- Removed: `app/launcher/inprocess.py`, `inprocess_client.py` (logic kept as `WorkerApi`), `run_inline`,
  `app/worker/main.py`, `app/worker/container.py`, idle reuse (`worker_idle_s`, `with_idle_reuse`), `POST .../next`,
  `HttpControlPlaneClient.next_run`/`for_run`, `ControlPlaneClient.next_run`.
- Commits: author Tung Nguyen, messages end with the two attribution lines of this project.

## Review Focus

- `sdlc-worker` missing or crashing at once under the `local` launcher: the run must end `FAILED` with the exit
  code and stderr tail in its error, never stay `RUNNING` (Task 5, `test_local_worker_that_cannot_start_fails_run`).
- Control plane stops while local workers run: their processes are terminated (no orphans) and the runs become
  `INTERRUPTED` at the next startup (Task 5, `test_shutdown_terminates_local_workers`).
- A worker from an older image calls without the contract header or with `X-SDLC-Contract: 2`: `426` with a
  message naming both versions, not a 404 or 500 (Task 4, `test_contract_version_checked`).
- A prompt rule or system text containing `$`, `${project.version}` or `$HOME` (common in Java/Gradle text) is
  passed verbatim; only `task.md` placeholders are substituted (Task 9, `test_rules_are_not_templates`).
- A follow-up job asks for a launcher the server does not allow: `422` and no job is created (Task 5,
  `test_follow_up_with_disabled_launcher_refused`).

---

### Task 1: uv workspace and the `contract` package

**Files:**
- Create: `packages/contract/pyproject.toml`, `packages/contract/src/sdlc_contract/__init__.py`
- Move (git mv): `app/core/states.py`→`sdlc_contract/states.py`, `app/core/human.py`→`human.py`,
  `app/core/mailbox.py`→`mailbox.py`, `app/core/repo_config.py`→`repo_config.py`,
  `app/core/validation.py`→`validation.py`, `app/core/clock.py`→`clock.py`, `app/worker/client.py`→`client.py`,
  `app/worker/wire.py`→`wire.py`, `app/agents/plan.py`→`plan.py`, `app/agents/secrets.py`→`secrets.py`
- Create: `sdlc_contract/errors.py` (holds `RunEnded`, moved out of `app/worker/human.py`)
- Create: `dev/rewrite_imports.py`
- Move tests: `tests/core/test_states.py`, `test_human.py`, `test_repo_config.py`, `test_validation.py`,
  `tests/worker/test_wire.py`, `tests/agents/test_secrets.py` → `packages/contract/tests/`
- Modify: root `pyproject.toml`, every importer (by script)

**Interfaces:**
- Produces: `sdlc_contract.{states,human,mailbox,repo_config,validation,clock,client,wire,plan,secrets,errors}`
  with today's names unchanged (`RunStatus`, `Stage`, `JobSpec`, `StageReport`, `ControlPlaneClient`,
  `job_to_json`, `PlanDoc`, `read_secret_file`, `RunEnded`, ...).
- Produces: `dev/rewrite_imports.py MAPPING_FILE PATH...` — rewrites `from X import` / `import X` / dotted strings in
  `.py`, `.ini` and `.toml` files by longest-prefix match on a `old.module = new.module` mapping; idempotent.

- [ ] **Step 1: Write the failing test** `packages/contract/tests/test_contract_imports.py`

```python
def test_contract_imports_nothing_from_the_repo() -> None:
    import ast, pathlib
    root = pathlib.Path(__file__).resolve().parents[1] / "src" / "sdlc_contract"
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else (
                [node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
            assert not [n for n in names if n.split(".")[0] in {"app", "sdlc_control_plane", "sdlc_worker"}], path

def test_run_ended_lives_in_the_contract() -> None:
    from sdlc_contract.errors import RunEnded
    from sdlc_contract.states import RunStatus
    assert RunEnded(RunStatus.CANCELLED, "x").status is RunStatus.CANCELLED
```

- [ ] **Step 2: Run** `uv run pytest packages/contract/tests -q` — Expected: FAIL (`No module named 'sdlc_contract'`).

- [ ] **Step 3: Workspace and package.** Root `pyproject.toml`: keep `[project] name = "agentic-sdlc"`, add
  `dependencies += ["sdlc-contract"]`, `[tool.uv.sources] sdlc-contract = { workspace = true }`,
  `[tool.uv.workspace] members = ["packages/*"]`; pytest `testpaths = ["tests", "packages"]`; mypy
  `files = ["app", "packages/*/src"]`, `mypy_path`/`explicit_package_bases` as needed. Package pyproject: name
  `sdlc-contract`, deps `pydantic`, build backend `uv_build`. Move the modules with `git mv`, move `RunEnded` into
  `errors.py` (re-export nothing from the old place), then run `dev/rewrite_imports.py` with the mapping
  `app.core.states=sdlc_contract.states`, ... and `app.worker.human.RunEnded` handled by moving the import line to
  `from sdlc_contract.errors import RunEnded`. `uv sync`.

- [ ] **Step 4: Run** `uv run pytest -q && uv run ruff check . && uv run mypy` — Expected: all pass (same count as
  before plus 2).

- [ ] **Step 5: Commit** `refactor: contract package (states, human, mailbox, repo config, client protocol, wire)`

### Task 2: `worker-core` and `worker-java` packages; stack discovery by entry point

**Files:**
- Create: `packages/worker-core/pyproject.toml` (name `sdlc-worker`, deps: `sdlc-contract`, `httpx`,
  `defusedxml`, `openhands-sdk==1.65.0`, `openhands-tools==1.65.0`, `pyyaml`, `pydantic-settings`),
  `packages/worker-java/pyproject.toml` (name `sdlc-worker-java`, deps `sdlc-worker`, `sdlc-contract`;
  `[project.entry-points."agentic_sdlc.stacks"] java = "sdlc_worker_java:JavaPack"`)
- Move: `app/worker/*` (except `main.py`, `container.py`), `app/agents/*`, `app/gates/*`, `app/workspace/*`,
  `app/stacks/base.py` → `packages/worker-core/src/sdlc_worker/{worker,agents,gates,workspace,stacks}/...`
  (keep sub-module names: `sdlc_worker.pipeline`, `sdlc_worker.agents.openhands.runner`, `sdlc_worker.gates.diff`,
  `sdlc_worker.workspace.git`, `sdlc_worker.stacks.base` ...; the `app/worker/*` modules go to the package root)
- Move: `app/stacks/java.py` → `packages/worker-java/src/sdlc_worker_java/__init__.py` (+ `pack.py`)
- Replace: `app/stacks/registry.py` → `sdlc_worker/stacks/registry.py` using entry points
- Move tests: `tests/{worker,agents,gates,workspace}` (minus cross-package ones, see Task 4) →
  `packages/worker-core/tests/`, `tests/stacks/test_java.py` → `packages/worker-java/tests/`; fixtures they read
  move along (`tests/fixtures/` → `packages/worker-core/tests/fixtures/`)

**Interfaces:**
- Consumes: Task 1 contract modules.
- Produces: `sdlc_worker.stacks.registry.get_pack(stack: str, *, timeout_s: float = 1800) -> StackPack` (raises
  `KeyError(f"no stack pack installed for {stack!r}")`), `available_stacks() -> list[str]`.

- [ ] **Step 1: Failing tests** in `packages/worker-core/tests/test_registry.py`:

```python
def test_java_is_found_through_the_entry_point() -> None:
    from sdlc_worker.stacks.registry import available_stacks, get_pack
    assert "java" in available_stacks()
    assert type(get_pack("java")).__module__.startswith("sdlc_worker_java")

def test_unknown_stack_names_it() -> None:
    import pytest
    from sdlc_worker.stacks.registry import get_pack
    with pytest.raises(KeyError, match="no stack pack installed for 'cobol'"):
        get_pack("cobol")
```

- [ ] **Step 2: Run** `uv run pytest packages/worker-core/tests/test_registry.py -q` — Expected: FAIL (import error).
- [ ] **Step 3:** Create the packages, `git mv` the modules, rewrite imports with `dev/rewrite_imports.py`,
  implement the registry with `importlib.metadata.entry_points(group="agentic_sdlc.stacks")`. Root project depends
  on both packages (workspace sources). The control plane still imports worker code in this task (Task 4 removes
  it); the old `tests/test_architecture.py` is updated to the new module paths only.
- [ ] **Step 4: Run** `uv run pytest -q && uv run ruff check . && uv run mypy` — Expected: all pass.
- [ ] **Step 5: Commit** `refactor: worker-core and worker-java packages; stacks found by entry point`

### Task 3: `WorkerSettings` and the `sdlc-worker` CLI

**Files:**
- Create: `packages/worker-core/src/sdlc_worker/settings.py`, `sdlc_worker/cli.py`
- Modify: `sdlc_worker/wiring.py` (takes `WorkerSettings`; uses `get_pack(job.stack)` per run instead of
  hard-coded `"java"`; `with_idle_reuse` deleted), `sdlc_worker/gating.py` (type `WorkerSettings`)
- Delete: `app/worker/container.py` (replaced by `cli.py`), its tests move to `packages/worker-core/tests/test_cli.py`
- Modify: `packages/worker-core/pyproject.toml` `[project.scripts] sdlc-worker = "sdlc_worker.cli:main"`

**Interfaces:**
- Produces: `class WorkerSettings(BaseSettings)` with `env_prefix="SDLC_"`, `env_file=None`, fields: `work_dir`,
  `git_author_name`, `git_author_email`, `git_username`, `git_token_file`, `java_home`, `build_timeout_s`,
  `llm_model`, `llm_base_url`, `llm_api_key_file`, `llm_input_cost_per_mtok`, `llm_output_cost_per_mtok`,
  `sonar_url`, `sonar_edition`, `sonar_token_file`, `sonar_task_timeout_s`, `prompts_dir: Path | None` (Task 9) —
  same defaults and blank-is-unset validator as today's `Settings`; no database, launcher or Git API token fields.
- Produces: `sdlc_worker.cli.main(argv: list[str] | None = None) -> int`; options `--run-id` (required, `>0`),
  `--control-plane` (default `$SDLC_CONTROL_PLANE_URL`), `--token-file` (default `$SDLC_RUN_TOKEN_FILE`); exit 2
  on missing options, 1 on a crash (secrets redacted), 0 otherwise.
- Produces: `build_worker(settings: WorkerSettings) -> WorkerFn`.

- [ ] **Step 1: Failing tests** `packages/worker-core/tests/test_cli.py` (ported from `test_container.py`):
  `test_cli_needs_run_id_and_token` (exit 2), `test_cli_crash_returns_1_and_redacts` (a `build_worker` stub raising
  with the token text in the message → exit 1, stderr without the token), and
  `test_worker_settings_have_no_control_plane_fields`:

```python
def test_worker_settings_have_no_control_plane_fields() -> None:
    from sdlc_worker.settings import WorkerSettings
    fields = set(WorkerSettings.model_fields)
    assert not fields & {"database_url", "git_api_token_file", "launcher", "worker_idle_s", "dispatcher_enabled"}
```

- [ ] **Step 2: Run** `uv run pytest packages/worker-core/tests/test_cli.py -q` — Expected: FAIL (no module).
- [ ] **Step 3:** Implement; `wiring.build_worker` resolves the pack per run from `client.get_job(run_id).stack`.
- [ ] **Step 4: Run** `uv run pytest -q && uv run mypy` — Expected: pass.
- [ ] **Step 5: Commit** `feat: WorkerSettings and the sdlc-worker CLI; no idle reuse`

### Task 4: Control plane without worker code: `WorkerApi`, `/internal/v1`, contract header, integration tests

**Files:**
- Rename: `app/launcher/inprocess_client.py` → `app/api/worker_api.py`, class `InProcessControlPlaneClient` →
  `WorkerApi` (same constructor; `next_run`, `_claim_next` deleted)
- Delete: `app/launcher/inprocess.py` (keep `fail_if_not_terminal`, `make_scm` → `app/launcher/common.py`),
  `app/worker/main.py`
- Modify: `app/api/main.py` (no `InProcessLauncher`; `app.state.worker_api = WorkerApi(...)`),
  `app/api/routes/internal.py` (prefix `/internal/v1/runs/{run_id}`; `/next` and `done_worker_run` deleted;
  contract dependency), `sdlc_worker/http_client.py` (prefix `/internal/v1`, header, no `next_run`/`for_run`),
  `sdlc_contract/client.py` (`next_run` removed), `app/core/settings.py` (`worker_idle_s` removed),
  `app/core/runs.py` (`replayed_claim`, `ended_ok`/`ended_within` removed)
- Create: `sdlc_contract/version.py` with `CONTRACT_VERSION = 1`, `CONTRACT_HEADER = "X-SDLC-Contract"`
- Create: `tests/integration/` with `harness.py`; move here every test that imports both sides:
  `tests/launcher/test_inprocess.py` (client tests become `WorkerApi` tests in `tests/api/test_worker_api.py`;
  inline-run tests use the harness), `tests/worker/test_http_client.py`, `tests/worker/test_idle_reuse.py`
  (deleted with the feature), `tests/worker/test_main.py` (deleted), `tests/api/test_e2e.py`, `tests/e2e/*`,
  `tests/docker/*`
- Modify: `tests/test_architecture.py` (see Step 1)

**Interfaces:**
- Consumes: `WorkerSettings`, `build_worker` (Task 3).
- Produces: `tests/integration/harness.py`: `run_over_http(run_id: int, factory: sessionmaker[Session], tmp:
  Path, worker_fn: WorkerFn, **settings) -> RunStatus` — builds `create_app(settings, factory)` (dispatcher off),
  claims the run, issues a token, runs `worker_fn(run_id, HttpControlPlaneClient(...))` over the app's
  `TestClient`, returns the run's final status.
- Produces: `WorkerApi` (control plane), methods unchanged from today's client minus `next_run`.

- [ ] **Step 1: Failing tests.** `tests/test_architecture.py`:

```python
CP = ROOT / "app"  # until Task 6 moves it to packages/control-plane/src/sdlc_control_plane
def test_control_plane_imports_no_worker_code() -> None:
    assert not _bad(CP.rglob("*.py"), forbidden=("sdlc_worker", "sdlc_worker_java"))

def test_worker_imports_no_control_plane_code() -> None:
    files = [*(ROOT / "packages/worker-core/src").rglob("*.py"), *(ROOT / "packages/worker-java/src").rglob("*.py")]
    assert not _bad(files, forbidden=("app", "sdlc_control_plane", "sqlalchemy"))
```

  And `tests/api/test_internal.py::test_contract_version_checked`:

```python
def test_contract_version_checked(client, session_factory) -> None:
    rid = claimed_run(session_factory); h = _auth(_token(session_factory, rid))
    assert client.get(f"/internal/v1/runs/{rid}/job", headers=h).status_code == 426
    r = client.get(f"/internal/v1/runs/{rid}/job", headers={**h, "X-SDLC-Contract": "2"})
    assert r.status_code == 426 and "1" in r.json()["detail"] and "2" in r.json()["detail"]
    assert client.get(f"/internal/v1/runs/{rid}/job", headers={**h, "X-SDLC-Contract": "1"}).status_code == 200
    assert client.get(f"/internal/runs/{rid}/job", headers=h).status_code == 404
```

- [ ] **Step 2: Run** `uv run pytest tests/test_architecture.py tests/api/test_internal.py -q` — Expected: FAIL
  (control plane imports `sdlc_worker`; old prefix answers).
- [ ] **Step 3:** Implement the rename and deletions; the contract check is a router dependency (missing header →
  `426 "worker contract version missing; this control plane speaks 1"`, other value →
  `426 "worker speaks contract 2; this control plane speaks 1"`). Port every inline-run test to
  `run_over_http`. `SDLC_LAUNCHER` default becomes `docker` until Task 5 adds `local`.
- [ ] **Step 4: Run** `uv run pytest -q && uv run ruff check . && uv run mypy` — Expected: pass.
- [ ] **Step 5: Commit** `refactor: control plane serves workers only over HTTP (/internal/v1, contract header)`

### Task 5: Launcher per run: `LocalLauncher`, `run.launcher`, image per stack

**Files:**
- Create: `app/launcher/local.py`, `app/db/migrations/versions/0007_run_launcher.py`
- Modify: `app/db/models.py` (`Run.launcher: Mapped[str] = mapped_column(String(16), default="docker")`),
  `app/core/settings.py` (`launcher: Literal["local","docker"] = "local"`, `launchers: str = "local,docker"`,
  `local_worker_cmd: str = "sdlc-worker"`; `allowed_launchers() -> frozenset[str]`), `app/core/runs.py`
  (`create_run(..., launcher: str)`, `create_follow_up(..., launcher: str)`), `app/api/schemas.py` (`RunCreate`,
  `FollowUpCreate`: `launcher: Literal["local","docker"] | None = None`; `RunOut.launcher: str`),
  `app/api/routes/runs.py`, `app/api/routes/work_items.py` (422 when not allowed), `app/launcher/dispatcher.py`
  (routes a claimed run to `launchers[run.launcher]`; capacity = global `max_parallel_runs`), `app/api/main.py`
  (builds the enabled launchers), `app/launcher/docker.py` (image `agentic-sdlc-worker-{stack}:{tag}`, no
  `get_pack`; argv ends with `sdlc-worker --run-id N --control-plane <url> --token-file /run/secrets/run_token`)
- Modify UI: `web/src/app/api/models.ts` (`launcher`), new-run form and follow-up form (optional select, default
  server's), run page shows it; specs
- Test: `tests/launcher/test_local.py`, `tests/api/test_runs.py`, `tests/api/test_work_items.py`,
  `tests/db/test_migrations.py`, `tests/launcher/test_dispatcher.py`, `tests/launcher/test_docker.py`

**Interfaces:**
- Produces: `class LocalLauncher(RunLauncher)`: `__init__(session_factory, settings, *, max_parallel: int, popen:
  Callable[..., subprocess.Popen[bytes]] = subprocess.Popen)`, `launch(run_id)`, `has_capacity()`,
  `shutdown(wait: bool)`. Per run: token in `work_dir/secrets/<id>/run_token` (`0700` dir, `0600` file), argv
  `[*shlex.split(local_worker_cmd), "--run-id", str(id), "--control-plane", control_plane_url, "--token-file",
  path]`, env = `os.environ` minus `SDLC_*` + the `PASSED_SETTINGS`/secret-file-path variables the Docker launcher
  passes (paths, not contents) + `SDLC_WORK_DIR`; a waiter thread removes the secrets dir and calls
  `fail_if_not_terminal(factory, id, f"worker exited {code}: {stderr tail 2000 chars}")` on a non-zero exit;
  `shutdown` sends SIGTERM, waits 10 s, then SIGKILL.

- [ ] **Step 1: Failing tests** (`tests/launcher/test_local.py`, using `[sys.executable, "-c", SCRIPT]` as the
  worker command):
  - `test_local_launch_passes_run_and_token_file` — script writes argv and the token file mode to a file; assert
    `--run-id <id>`, `--control-plane http://127.0.0.1:8100`, mode `0o600`, and no env value equals the token.
  - `test_local_worker_that_cannot_start_fails_run` — command `/nonexistent/sdlc-worker` and a script that prints
    `boom` to stderr and exits 3: run `FAILED`, error starts with `worker exited` / names the missing file, contains
    `boom`.
  - `test_shutdown_terminates_local_workers` — script sleeps 60 s; `shutdown(wait=True)` returns within 15 s and the
    process is gone; after `Dispatcher` recovery the run is `INTERRUPTED`.
  - `tests/api/test_runs.py::test_launcher_per_run` — `POST /api/runs` with `launcher: "docker"` → `RunOut.launcher
    == "docker"`; omitted → settings default; with `SDLC_LAUNCHERS=docker`, `launcher: "local"` → 422.
  - `tests/api/test_work_items.py::test_follow_up_with_disabled_launcher_refused` — 422, job count unchanged.
  - `tests/db/test_migrations.py::test_0007_sets_docker_on_existing_runs` — upgrade from 0006 with a run row →
    `launcher == "docker"`; downgrade drops the column.
  - `tests/launcher/test_dispatcher.py::test_dispatcher_routes_by_launcher` — two fake launchers; a `local` run goes
    to the local one.
  - `tests/launcher/test_docker.py` — image `agentic-sdlc-worker-java:dev`, argv tail `sdlc-worker --run-id 7
    --control-plane ... --token-file /run/secrets/run_token`.
- [ ] **Step 2: Run** those tests — Expected: FAIL.
- [ ] **Step 3:** Implement as in Interfaces; UI select shows `local`/`docker`, omitted when default.
- [ ] **Step 4: Run** `uv run pytest -q && uv run mypy && (cd web && npx ng test --watch=false)` — Expected: pass.
- [ ] **Step 5: Commit** `feat: launcher chosen per run (local subprocess or docker); image per stack`

### Task 6: `control-plane` package

**Files:**
- Create: `packages/control-plane/pyproject.toml` (name `sdlc-control-plane`, deps `sdlc-contract`, `fastapi`,
  `uvicorn`, `pydantic-settings`, `sqlalchemy`, `alembic`, `psycopg[binary]`, `httpx`;
  `[project.scripts] sdlc-control-plane = "sdlc_control_plane.serve:main"` binding `127.0.0.1:8100` by default)
- Move: `app/api`, `app/core` (remaining services, settings), `app/db`, `app/launcher`, `app/scm` →
  `packages/control-plane/src/sdlc_control_plane/{api,core,db,launcher,scm}`; `tests/{api,core,db,launcher,scm}`
  → `packages/control-plane/tests/`
- Modify: `alembic.ini` (`script_location = %(here)s/packages/control-plane/src/sdlc_control_plane/db/migrations`),
  `dev/ui_e2e_server.py`, `dev/gitea_setup.py` imports, `Settings.web_dir` default (repo `web/dist/web/browser`
  resolved from `SDLC_WEB_DIR` or the repo root when run from a checkout)
- Delete: `app/` (empty)

**Interfaces:**
- Produces: `sdlc_control_plane.api.main:create_app`, `app = create_app()` for `uvicorn
  sdlc_control_plane.api.main:app`.

- [ ] **Step 1: Failing test** `tests/test_architecture.py`: `CP = ROOT / "packages/control-plane/src"`, plus
  `test_no_app_package_left`: `assert not (ROOT / "app").exists()`.
- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3:** Move, rewrite imports, update `alembic.ini`, root deps on `sdlc-control-plane`.
- [ ] **Step 4: Run** `uv run pytest -q && uv run alembic upgrade head` (SQLite temp URL) `&& uv run mypy` — Expected:
  pass.
- [ ] **Step 5: Commit** `refactor: control-plane package; app/ is gone`

### Task 7: Contract files and drift tests

**Files:**
- Create: `packages/contract/src/sdlc_contract/schemas.py` (`SCHEMA_TYPES: dict[str, type]` → `JobSpec`,
  `StageReport`, `HumanRequest`, `HumanReply`, `MailMessage`, `PlanDoc`, `RepoConfig`;
  `schema_json(name) -> str` via `pydantic.TypeAdapter(...).json_schema()`, `json.dumps(indent=2, sort_keys=True)`)
- Create: `packages/contract/schemas/*.json`, `packages/contract/openapi.json`, `dev/contract_files.py` (`--write`
  regenerates both)
- Test: `packages/contract/tests/test_schema_files.py`, `packages/control-plane/tests/api/test_openapi_contract.py`

**Interfaces:**
- Produces: `openapi.json` = `create_app(...).openapi()` filtered to paths starting with `/internal/v1/`, with only
  the components those paths reference, dumped with `indent=2, sort_keys=True`.

- [ ] **Step 1: Failing tests**:

```python
def test_schema_files_match_models() -> None:
    from sdlc_contract.schemas import SCHEMA_TYPES, schema_json
    for name in SCHEMA_TYPES:
        assert (SCHEMAS / f"{name}.json").read_text() == schema_json(name) + "\n", f"run dev/contract_files.py --write"

def test_openapi_file_matches_internal_api() -> None:
    assert OPENAPI.read_text() == internal_openapi_json(create_app(test_settings())) + "\n"
```

- [ ] **Step 2: Run** — Expected: FAIL (files missing).
- [ ] **Step 3:** Implement, run `uv run python dev/contract_files.py --write`.
- [ ] **Step 4: Run** `uv run pytest packages/contract packages/control-plane -q` — Expected: pass.
- [ ] **Step 5: Commit** `feat: checked-in contract files (internal OpenAPI, JSON Schemas) with drift tests`

### Task 8: Package-level architecture test (final rules)

**Files:** Modify `tests/test_architecture.py`.

- [ ] **Step 1: Test** — one parametrised test over the four packages with the allowed top-level imports of the
  Global Constraints (`sdlc_contract`: none of this repo; `sdlc_control_plane`: `sdlc_contract`; `sdlc_worker`:
  `sdlc_contract`; `sdlc_worker_java`: `sdlc_worker`, `sdlc_contract`), plus `sqlalchemy` forbidden outside
  `sdlc_control_plane`, plus each `pyproject.toml`'s workspace dependencies equal to the allowed set.
- [ ] **Step 2: Run** `uv run pytest tests/test_architecture.py -q` — Expected: PASS (Tasks 1–7 already comply); to
  prove it bites, temporarily add `import sdlc_worker` to a control-plane module, see FAIL, revert.
- [ ] **Step 3: Commit** `test: architecture rules per package`

### Task 9: Prompts as files

**Files:**
- Create: `packages/worker-core/src/sdlc_worker/prompts.py`, `prompts/common/{plan,tests,implement,review,triage}/`
  (`profile.yaml`, `system.md`, `task.md`, `rules/.gitkeep`), `packages/worker-java/prompts/<step>/rules/*.md`
  (Java-only text moved out of the common prompts)
- Delete: `sdlc_worker/agents/profiles/*.yaml`, `sdlc_worker/agents/prompts/*.md` (contents moved);
  `plan_prompt`, `tests_prompt`, `implement_prompt`, `review_prompt` become `render_task(step, **values)` calls
- Modify: `sdlc_worker/agents/profiles.py` (`load_profile(step, stack)` reads via the loader),
  `sdlc_worker/agent_stages.py`, `sdlc_worker/agents/triage.py`, `WorkerSettings.prompts_dir` (default: repo
  `prompts/` when run from a checkout, `/opt/sdlc/prompts` in the image), `JavaPack.prompts_dir() -> Path`
- Test: `packages/worker-core/tests/test_prompts.py`

**Interfaces:**
- Produces: `STEP_VARIABLES: Mapping[str, frozenset[str]]` (`plan`: `request plan_schema paths previous feedback`;
  `tests`: `request plan stub_body build previous feedback`; `implement`: `request plan build previous feedback`;
  `review`: `request plan run_base changed diff truncated criteria previous feedback`; `triage`: `failure report`);
  `@dataclass(frozen=True) class StepPrompts: profile: AgentProfile; system: str; task: string.Template; files:
  tuple[tuple[str, str], ...]` (relative path, sha256); `load_step(step: str, common: Path, stack: Path) ->
  StepPrompts`; `check_all(common: Path, stack: Path) -> None` (raises `PromptError` naming the file);
  `StepPrompts.render(**values: str) -> str` (`Template.substitute`; empty-string values for absent sections).
- Behaviour: a stack file replaces the common file of the same name; `system` = system.md + `"\n\n"`.join(common
  rules sorted by name, then stack rules sorted by name); `rules` and `system.md` are never templated.

- [ ] **Step 1: Failing tests** (tmp dirs as layers):
  - `test_stack_file_replaces_common` / `test_rules_append_common_first_in_name_order`.
  - `test_rules_are_not_templates` — a rule `Use ${project.version} and $HOME.` appears verbatim in `system`.
  - `test_unknown_placeholder_is_refused` — `task.md` with `${nope}` → `PromptError` naming `task.md` and `nope`.
  - `test_missing_task_file_is_refused` — no `task.md` in either layer → `PromptError`.
  - `test_shipped_prompts_are_complete` — `check_all(REPO/"prompts/common", REPO/"packages/worker-java/prompts")`.
  - `test_prompt_hashes_are_logged` (in `test_agent_stages.py`) — after a Plan stage, the client log has
    `prompt files: common/plan/system.md=<12 hex>, ...`.
  - The existing prompt tests (`test_prompts_show_earlier_jobs_only_when_there_are_some`,
    `test_plan_prompt_lists_the_paths_later_stages_may_change`, review prompt tests) keep their assertions on the
    rendered text.
- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3:** Implement; move today's texts byte-for-byte into the files (section headers `# Request`,
  `# Plan (...)`, `# Earlier jobs on this branch`, `# Paths each stage may change`, `# Feedback` keep their wording);
  `sdlc-worker` calls `check_all` before taking the run and exits 1 with the `PromptError` text.
- [ ] **Step 4: Run** `uv run pytest -q && uv run mypy` — Expected: pass.
- [ ] **Step 5: Commit** `feat: agent prompts are files (common and per stack), checked at start and hashed per run`

### Task 10: Images

**Files:** Modify `Dockerfile`, `.dockerignore`; Test `tests/integration/docker/test_image.py`.

- [ ] **Step 1: Failing tests** (`@pytest.mark.docker`): `test_worker_image_runs_cli` (`docker run --rm
  agentic-sdlc-worker-java:test sdlc-worker` exits 2 with the usage message), `test_worker_image_has_prompts`
  (`/opt/sdlc/prompts/common/plan/task.md` and `/opt/sdlc/prompts/java` exist), `test_control_plane_image_has_no_worker`
  (`python -c "import sdlc_worker"` fails, `java -version` not found).
- [ ] **Step 2: Run** `SDLC_DOCKER_TESTS=1 uv run pytest tests/integration/docker -m "docker and not gitea" -q` —
  Expected: FAIL.
- [ ] **Step 3:** Targets: `base` (Python, git, ripgrep, uv; `uv sync --frozen --no-dev --package sdlc-worker`;
  `COPY prompts/common /opt/sdlc/prompts/common`), `worker-java` (base + Temurin JDK 21 + `--package
  sdlc-worker-java`; `COPY packages/worker-java/prompts /opt/sdlc/prompts/java`; `ENV SDLC_PROMPTS_DIR=/opt/sdlc/prompts`;
  `ENTRYPOINT`-less, `CMD ["sdlc-worker"]`), `control-plane` (Python + `--package sdlc-control-plane` + `web/dist`).
- [ ] **Step 4: Run** the docker tests including `gitea` with `SDLC_GITEA_TESTS=1` — Expected: pass.
- [ ] **Step 5: Commit** `build: worker-java and control-plane images from the workspace packages`

### Task 11: Dev flow, Playwright, docs

**Files:** Modify `dev/ui_e2e_server.py` (`launcher="local"`, `local_worker_cmd` = the venv's `sdlc-worker`),
`web/playwright.config.ts` (if paths change), `docs/architecture.md` (§3.1 packages, §7 launchers, §9 internal API
`/internal/v1` + contract files, §4 prompts as files, §12 k8s constraints, decision log lines), `docs/dev-setup.md`,
`docs/roadmap.md` (A done; B, E, D, C listed with the spec appendix), `CLAUDE.md` (commands; rule 1 "only through
`ControlPlaneClient` over HTTP"; layout), `.pre-commit-config.yaml` paths.

- [ ] **Step 1:** `cd web && npm run e2e` — Expected before the change: FAIL (in-process launcher gone).
- [ ] **Step 2:** Update the dev server and docs.
- [ ] **Step 3: Run** the full gate: `uv run pytest -q`, `uv run ruff check . && uv run ruff format --check . &&
  uv run mypy`, `cd web && npx ng test --watch=false && npx ng build && npm run e2e`,
  `SDLC_GITEA_TESTS=1 uv run pytest -m "gitea and not docker"`, `SDLC_DOCKER_TESTS=1 SDLC_GITEA_TESTS=1 uv run pytest
  -m docker` — Expected: all pass.
- [ ] **Step 4: Commit** `docs: packages, launchers, contract and prompt files`

### Task 12: Real runs (acceptance, costs LLM money — ask before running)

- [ ] **Step 1:** Control plane on the LAN address with `SDLC_LAUNCHERS=local,docker`; queue the greeting request
  on `spring-sample` once with `launcher=local` and once with `docker`.
- [ ] **Step 2:** Expected: both reach the pre-PR approval, the run logs list the prompt files with hashes, and after
  approval both push to Gitea and update or open a PR. Record run ids in the ledger.
