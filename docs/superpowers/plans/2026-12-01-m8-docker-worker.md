# M8 — Docker Worker Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A run can execute in a hardened Docker container per run, picked by the stack pack's image:
- the worker talks to the control plane only over the internal HTTP API with a run-scoped token;
- it receives its secrets as read-only files under `/run/secrets/`;
- the same end-to-end run (sample repository on the dev Gitea, real gates, PR) works in the container, and no secret
  value appears in the container's environment, its logs or the stored run logs.

**Architecture:**
- **Internal API:**
  - The control plane gains `/internal/runs/{id}/...`, one route per `ControlPlaneClient` method.
  - Each route delegates to the existing `InProcessControlPlaneClient`, which already holds all the logic.
  - Every route checks the run-scoped bearer token against `run.worker_token_hash`.
- **Worker side:**
  - `HttpControlPlaneClient` implements the same protocol over httpx:
    - log lines are batched and exact secret values redacted before they leave;
    - connect errors are retried.
  - The worker wiring moves out of `app/launcher` into `app/worker/wiring.py`, so the container entry point
    `python -m app.worker.container` needs no control-plane code.
- **`DockerLauncher`** runs `docker run` through the CLI (no Docker SDK dependency):
  - non-root (the host user's uid and gid), read-only root, `--cap-drop=ALL`, `no-new-privileges`;
  - PID, CPU and memory limits;
  - a bind-mounted run directory and a named cache volume per repository;
  - each secret file mounted read-only;
  - a thread waits for the container and fails the run if the worker crashed.

**Tech Stack:**
- Docker `29.x` CLI (installed).
- `python:3.12-slim-bookworm`, `ghcr.io/astral-sh/uv` (the uv binary), and `eclipse-temurin:21-jdk` (the JDK copied
  into `worker-java`).
- Existing Python dependencies (httpx, FastAPI). No new package.

**Spec:**
- `docs/roadmap.md` (M8);
- `docs/architecture.md` §2, §9 (internal API), §11, §12.2 (secrets as files, log batches scanned), §12.3 (container
  hardening), §14;
- `CLAUDE.md` rules 1, 4, 7 and 9;
- `docs/dev-setup.md` §7.

User decisions (2026-11-30):
- Docker, not rootless Podman;
- **skip gVisor**;
- **skip the egress allowlist and proxy for now**. Leave both as documented follow-ups; do not build them in M8.

## Global Constraints

- **The worker never touches the database.** `tests/test_architecture.py` also covers the new
  `app/worker/container.py`, `wiring.py`, `http_client.py` and `wire.py`; only `app/worker/main.py` stays exempt.
- **Secrets are files, never environment variables, argv or logs.**
  - The container gets each secret as a read-only bind mount under `/run/secrets/` and `SDLC_*_FILE` paths to them.
  - The run token is a fresh `secrets.token_urlsafe(32)` written to a 0600 file. Only its sha256 is stored
    (`run.worker_token_hash`).
  - `docker run` argv, `docker inspect` env and container logs never contain a secret value.
- **Never mount the Docker socket** into a worker. No Docker inside the image.
- **The control plane binds to `127.0.0.1` only.**
  - Workers reach it with `--network host` (decision 5); `SDLC_CONTROL_PLANE_URL` defaults to
    `http://127.0.0.1:8100`.
  - Internal routes accept only a valid run token for that run, and only while the run is not terminal.
- **Defaults stay the same:** `SDLC_LAUNCHER` defaults to `inprocess`, and the existing tests stay green unchanged.
- **Tests:**
  - Docker tests carry `@pytest.mark.docker` and run only with `SDLC_DOCKER_TESTS=1`.
  - The default suite stays offline and Docker-free; `DockerLauncher` unit tests use a fake `docker` runner.
- **Python:** `mypy --strict`, ruff 120.
- **Branch and commits:** branch `m8-docker-worker`; commit only, never push.

## Design decisions this plan makes

1. **Internal API** (`app/api/routes/internal.py`, prefix `/internal/runs/{run_id}`):

   | Route | Client method |
   |---|---|
   | `GET /job` | `get_job` |
   | `POST /stages/{stage}/start` | `stage_started` |
   | `POST /stages/{stage}/finish` (StageReport JSON) | `stage_finished` |
   | `POST /logs` (`[{stage, level, text}]`, ≤ 500 lines) | `log` |
   | `POST /heartbeat` | `heartbeat` |
   | `PUT /artifacts/{name}` (raw body ≤ 16 MB) | `put_artifact`, which returns `{version}` |
   | `POST /finish` (`{status, error}`) | `finish_run` |
   | `POST /human-requests` (HumanRequest JSON) | `request_human`, which returns `{id}` |
   | `GET /human-requests/{rid}?wait=` (≤ 30 s) | `human_reply` |
   | `POST /pr` (`{title, body}`) | `open_pr`, which returns `{url}` |

   - **Implementation:** the routes call an `InProcessControlPlaneClient` built from the app's settings: the
     artifact dir, the approval expiry, the SCM factory (`make_scm`), the git base URL, and the app's stop event.
   - **Auth:** `Authorization: Bearer <token>` is checked with `hmac.compare_digest` against
     `run.worker_token_hash`.
     - A missing or wrong token, or a run without a token hash, gives 401.
     - A run in `TERMINAL` gives 409.
   - **Errors:**
     - `NotFound` → 404;
     - `InvalidTransition` and `ValueError` (for example finishing a stage that is not running) → 409;
     - `ScmError` → 502;
     - `RunEnded` from `human_reply` (control plane stopping) → 503.
2. **Wire format** (`app/worker/wire.py`, pure, shared by both sides):
   - `job_to_json` and `job_from_json`;
   - `report_to_json` and `report_from_json`;
   - `request_to_json` and `request_from_json`;
   - `reply_to_json` and `reply_from_json`.

   Enums are sent as their values, tuples as lists, and `inline_comments` as dicts.
3. **`HttpControlPlaneClient(base_url, run_id, token_file, *, http: httpx.Client | None = None, secret_values=())`**:
   - It reads the token file once.
   - **Log batching:** lines are buffered and flushed when 50 are waiting, when 1 s has passed since the first
     buffered line, before every other call, and on `close()`.
   - **Redaction:** every exact secret value of at least 8 characters (the configured secret files plus the run
     token) is replaced with `[redacted]` in log text before sending.
   - **Retries:** only `httpx.ConnectError` and `ConnectTimeout` (the request never reached the server), 3 attempts
     with 0.5 s and 1 s backoff. Anything else raises `ControlPlaneError(status, detail)`.
   - **Long poll:** `human_reply` uses `wait_s` ≤ 30 and a read timeout of `wait_s + 10`. A 503 raises
     `RunEnded(INTERRUPTED)`.
4. **Worker wiring moves:**
   - `default_worker_fn(settings)` and `publisher(settings)` move from `app/launcher/inprocess.py` to
     `app/worker/wiring.py`, as `build_worker(settings) -> WorkerFn` and `publisher(settings)`. The launcher module
     re-exports both names, so existing callers keep working.
   - `app/worker/container.py` `main(argv) -> int` runs one run in the container:
     1. it reads `Settings()` from env (no `.env` file in the image);
     2. it builds `HttpControlPlaneClient(settings.control_plane_url, run_id, settings.run_token_file,
        secret_values=...)`;
     3. it runs `build_worker(settings)(run_id, client)` and returns 0, or 1 when the worker raised. The client is
        closed in `finally`.
   - New settings:
     - `control_plane_url: str = "http://127.0.0.1:8100"`;
     - `run_token_file: Path | None = None`;
     - `launcher: Literal["inprocess", "docker"] = "inprocess"`;
     - `docker_network: str = "host"`, `worker_cpus: float = 2`, `worker_memory: str = "4g"`,
       `worker_pids: int = 1024`, `worker_image_tag: str = "dev"`, `docker_bin: str = "docker"`.
5. **Network: `--network host` in V1 dev.**
   - Workers reach `127.0.0.1:8100` (control plane), `localhost:3000` (Gitea, the repository URL as registered)
     and `127.0.0.1:9000` (Sonar), with no second listener and no URL rewriting.
   - This is weaker than a dedicated network, and it is accepted for the PoC: V1 has no sandbox and no egress
     allowlist (user decision), and the in-process worker already had the host's full access.
   - Recorded in §12.3 and §17 as a follow-up, together with the egress proxy and gVisor.
6. **`DockerLauncher(session_factory, settings, *, max_parallel, run=subprocess.run, popen=subprocess.Popen)`**
   (`app/launcher/docker.py`):
   - **Launch:**
     - It issues the token with `RunService.issue_worker_token(run_id) -> str` (stores the sha256 hex).
     - It writes `<work_dir>/secrets/<run_id>/run_token` (directory 0700, file 0600) and creates
       `<work_dir>/runs/<run_id>/`.
     - It starts `docker run --detach --name sdlc-run-<id> --label agentic-sdlc.run=<id>` with:
       - `--user <uid>:<gid>`, `--read-only`, `--tmpfs /tmp:rw,size=1g`, `--cap-drop ALL`,
         `--security-opt no-new-privileges`;
       - `--pids-limit`, `--cpus`, `--memory`, `--network`;
       - `-v <host run dir>:/work/runs/<id>`;
       - `-v sdlc-cache-<sha16 of repo url>:/work/cache/<sha16>` (the named volume per repository; the worker's
         `repo_cache_dir` gives the same path);
       - one `-v <host secret file>:/run/secrets/<name>:ro` per configured secret: `llm_api_key`, `sonar_token`,
         `git_token` and `run_token`. The Git API token is **never** mounted: it is control-plane only.
       - `-e` only for non-secret settings and the `*_FILE` paths:
         - `SDLC_RUN_ID`, `SDLC_CONTROL_PLANE_URL`, `SDLC_WORK_DIR=/work`;
         - `SDLC_LLM_MODEL`, `SDLC_LLM_BASE_URL`, and the two price settings;
         - `SDLC_SONAR_URL`, `SDLC_SONAR_EDITION`, `SDLC_SONAR_TASK_TIMEOUT_S`, `SDLC_BUILD_TIMEOUT_S`;
         - `SDLC_GIT_BASE_URL`, `SDLC_GIT_USERNAME`, `SDLC_GIT_AUTHOR_NAME`, `SDLC_GIT_AUTHOR_EMAIL`;
         - `SDLC_JAVA_HOME=/opt/java/openjdk`, `HOME=/tmp/home`;
         - `SDLC_LLM_API_KEY_FILE=/run/secrets/llm_api_key` and the other secret paths;
       - the image `agentic-sdlc-worker-<pack>:<tag>`, then `python -m app.worker.container --run-id <id>`.
   - **Picking the image:** `StackPack.image_name` (JavaPack: `agentic-sdlc-worker-java`) plus
     `settings.worker_image_tag`.
   - **Waiting:** a daemon thread runs `docker wait sdlc-run-<id>`. On a non-zero exit code it calls
     `fail_if_not_terminal(..., "worker container exited with code N")`, then `docker rm`. It then removes the
     secrets dir and frees capacity.
   - **Shutdown:** `shutdown(wait)` runs `docker stop -t 10` for every tracked container. Their runs are marked
     `INTERRUPTED` at the next startup, as today.
   - **Selection:** `create_app` picks `DockerLauncher` when `settings.launcher == "docker"`.
7. **Images** (`Dockerfile`, multi-stage, one shared base):
   - **`base`:**
     - `python:3.12-slim-bookworm` plus `git` and `ripgrep`;
     - uv from `ghcr.io/astral-sh/uv:0.9`;
     - `uv sync --frozen --no-dev` into `/opt/venv`, then `app/` and `samples/`-free sources;
     - `WORKDIR /work`, `ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1`;
     - a non-root `USER 1000:1000` default.
   - **`worker-java`:** `base` plus `COPY --from=eclipse-temurin:21-jdk /opt/java/openjdk /opt/java/openjdk`.
   - **`control-plane`:** `base` plus `web/dist/web/browser`, with CMD uvicorn on `127.0.0.1:8100`. It is
     built for completeness, but the dev flow runs the control plane on the host.
   - **`.dockerignore`:** `.git`, `.venv`, `web/node_modules`, `web/.angular`, `.cache`, `.superpowers`,
     `**/build`, `**/.gradle`, `.env`, and `*.db`.

## Review Focus

1. **A secret leaks into the container's metadata or logs:**
   - the LLM key in `docker inspect` env;
   - the run token in `ps` argv;
   - a gate log line that prints the Sonar token;
   - the Git API token mounted into the worker.

   Expected: none of these happen. Log text is redacted before it leaves; the API token file is not mounted.
   Tests:
   - `test_docker_argv_has_no_secret_values` and `test_api_token_never_mounted` (Task 5);
   - `test_http_client_redacts_secrets_in_logs` (Task 2);
   - the acceptance checks on `docker inspect`, `docker logs` and `log_line` (Task 6).
2. **A forged or stale token:**
   - another run's token;
   - a token after the run ended;
   - no `Authorization` header.

   Expected: 401 or 409, and nothing changes. Tests: `test_internal_auth` (Task 1).
3. **The worker container dies or hangs:**
   - an OOM kill or a crash before `finish_run`;
   - the control plane restarts while containers run.

   Expected: the run ends `FAILED` with the exit code, or `INTERRUPTED` after a restart; the container and its
   secrets dir are removed. Tests: `test_container_crash_fails_run`, `test_shutdown_stops_containers` (Task 5).
4. **The network is flaky between worker and control plane.**
   - Expected: connect errors are retried; a non-idempotent call is never sent twice once it reached the server;
     the long poll survives a 30 s wait.
   - Tests: `test_http_client_retries_connect_errors_only`, `test_human_reply_long_poll` (Task 2).
5. **Files the container creates on the bind mount belong to the host user** (`--user uid:gid`), so the next run,
   or a human inspecting the workspace, is not blocked by root-owned files.
   - Test: the acceptance test checks `stat().st_uid == os.getuid()` on the run's repository directory (Task 6).

---

### Task 1: Wire format and internal API with run-scoped tokens

**Files:**
- Create: `app/worker/wire.py`, `app/api/routes/internal.py`
- Modify:
  - `app/core/runs.py` (`issue_worker_token`, `check_worker_token`);
  - `app/api/main.py` (router; the app always has `state.stop`, a `threading.Event`);
  - `app/launcher/inprocess.py` (`client_factory` reused by the routes).
- Test: `tests/worker/test_wire.py`, `tests/api/test_internal.py`, `tests/core/test_runs.py`

**Interfaces:**
- Produces:
  - **`app/worker/wire.py`:** the codec functions of decision 2. Round trips are exact, for example a `HumanRequest`
    with artifacts, choices and `suggested_reentry`, or a `HumanReply` with inline comments and a plan.
  - **`RunService`:**
    - `issue_worker_token(run_id) -> str`;
    - `check_worker_token(run_id, token: str) -> Run`, which raises `InvalidToken` (a new exception) or
      `InvalidTransition` when the run is terminal.
  - **Routes:** the decision 1 table.
- [ ] **Step 1: Write the failing tests.**
  - `test_wire_round_trips`.
  - `test_internal_auth`:
    - no header → 401;
    - a wrong token → 401;
    - another run's token → 401;
    - the right token → 200;
    - after `finish_run(DONE)` the same token → 409.
  - `test_internal_routes_drive_a_run`, with a claimed run and `issue_worker_token`, through `TestClient`:
    - `job` → the JobSpec JSON;
    - stage start and finish;
    - logs (a batch of 2 → 2 `log_line` rows);
    - a PUT artifact returns versions 1 then 2;
    - heartbeat;
    - a human request → the run is `AWAITING_APPROVAL`; it is decided through the public API; a GET reply returns
      decided;
    - finish `DONE`.
  - `test_internal_errors`:
    - finishing a stage that is not running → 409;
    - a 17 MB artifact → 413;
    - 501 log lines → 422.
- [ ] **Step 2: Run** `uv run pytest tests/worker/test_wire.py tests/api/test_internal.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** The token hash is `hashlib.sha256(token.encode()).hexdigest()`.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: internal worker API with run-scoped tokens`.

### Task 2: `HttpControlPlaneClient`

**Files:**
- Create: `app/worker/http_client.py`
- Test: `tests/worker/test_http_client.py`

**Interfaces:**
- Consumes: Task 1 routes and codec.
- Produces:
  - `HttpControlPlaneClient` (decision 3), which implements every `ControlPlaneClient` method plus `close()`;
  - `ControlPlaneError(Exception)` with `.status` and `.detail`;
  - `redact(text, secrets) -> str`.
- [ ] **Step 1: Write the failing tests.** They use `TestClient(create_app(...))` as the injected `httpx.Client`
  against a SQLite DB.
  - `test_pipeline_over_http`:
    - `run_worker(rid, HttpControlPlaneClient(...), workspace_factory=git factory, human=HumanLoop(poll_s=0.05))`
      on a supervised run;
    - a thread approves each pending request through the public API;
    - result `DONE`, with stage results and log lines stored.
  - `test_http_client_redacts_secrets_in_logs`: with secret values `("s3cr3t-value-123",)`, a log line containing
    it is stored as `... [redacted] ...`; the run token is redacted too.
  - `test_log_batching`: 3 `log` calls send no request until a flush; `heartbeat()` flushes first (call order on a
    recording transport).
  - `test_http_client_retries_connect_errors_only`:
    - a transport raising `ConnectError` twice then answering → success;
    - a 500 → `ControlPlaneError` after one attempt;
    - a `ReadTimeout` on `finish` is not retried.
  - `test_human_reply_long_poll`: `wait_s=2` with a decision after 0.5 s → decided; a 503 → `RunEnded(INTERRUPTED)`.
- [ ] **Step 2: Run** `uv run pytest tests/worker/test_http_client.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: HTTP control plane client with log batching and redaction`.

### Task 3: Worker wiring and container entry point

**Files:**
- Create: `app/worker/wiring.py`, `app/worker/container.py`
- Modify:
  - `app/launcher/inprocess.py` (re-export `default_worker_fn = build_worker` and `publisher`);
  - `app/core/settings.py` (decision 4 settings);
  - `app/stacks/base.py` and `app/stacks/java.py` (`image_name`);
  - `tests/test_architecture.py` (it already scans `app/worker`; assert `container.py` is covered).
- Test: `tests/worker/test_container.py`, `tests/core/test_settings.py`, `tests/stacks/test_java.py`

**Interfaces:**
- Produces:
  - `build_worker(settings: Settings) -> WorkerFn` and `publisher(settings) -> Publisher`;
  - `container.main(argv: list[str] | None = None) -> int`;
  - `JavaPack.image_name == "agentic-sdlc-worker-java"`.
- [ ] **Step 1: Write the failing tests.**
  - `test_container_main_runs_over_http`:
    - env `SDLC_RUN_ID`, `SDLC_CONTROL_PLANE_URL` and a token file;
    - monkeypatch `container.make_http` to return a `TestClient`;
    - an autonomous run on a `file://` remote with the fake Gradle wrapper → exit 0, run `DONE`.
  - `test_container_main_crash_returns_1`: a bad token → `ControlPlaneError` → exit 1, and no secret appears in the
    printed error.
  - `test_settings_launcher_defaults`: `inprocess`, `host`, 2, `4g`, 1024, `dev`.
  - `test_worker_modules_have_no_db_imports` (architecture): `container.py`, `wiring.py`, `http_client.py` and
    `wire.py` are scanned.
- [ ] **Step 2: Run** `uv run pytest tests/worker/test_container.py tests/test_architecture.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS: the moved wiring keeps every launcher test green.
- [ ] **Step 5: Commit:** `refactor: worker wiring outside the launcher; container entry point`.

### Task 4: Dockerfile and images

**Files:**
- Create: `Dockerfile`, `.dockerignore`, `tests/docker/__init__.py`, `tests/docker/test_image.py`
- Modify: `pyproject.toml` and `tests/conftest.py` (marker `docker`, `SDLC_DOCKER_TESTS`)
- Test: `tests/docker/test_image.py`

**Interfaces:**
- Produces: the images `agentic-sdlc-worker-java:<tag>` and `agentic-sdlc-control-plane:<tag>` (decision 7).
- [ ] **Step 1: Write the failing tests** (`@pytest.mark.docker`; they build with `docker build --target worker-java
  -t agentic-sdlc-worker-java:test .` once per session).
  - `test_image_runs_as_non_root`: `id -u` prints 1000.
  - `test_image_has_tools`:
    - `git --version`, `rg --version`, and `/opt/java/openjdk/bin/java -version` (21) succeed;
    - `python -c "import app.worker.container, openhands.sdk"` succeeds.
  - `test_image_has_no_secrets_or_docker`:
    - no `docker` binary;
    - no `.env`;
    - `/run/secrets` is empty or absent;
    - `env` has no `SDLC_*_KEY` value.
- [ ] **Step 2: Run** `SDLC_DOCKER_TESTS=1 uv run pytest -m docker -q`. Expected: FAIL (no Dockerfile).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run Step 2's command** (a few minutes for the first build). Expected: PASS.
- [ ] **Step 5: Commit:** `feat: multi-stage Dockerfile with the Java worker image`.

### Task 5: `DockerLauncher`

**Files:**
- Create: `app/launcher/docker.py`
- Modify: `app/api/main.py` (launcher selection)
- Test: `tests/launcher/test_docker.py`

**Interfaces:**
- Consumes: `RunService.issue_worker_token` (Task 1), `StackPack.image_name` (Task 3), `fail_if_not_terminal`.
- Produces: `DockerLauncher` (decision 6; attribute `keep_containers: bool = False` skips `docker rm`, for the
  acceptance test's `docker inspect`), `docker_run_argv(run_id, settings, *, token_file, run_dir, cache_volume,
  image, uid, gid) -> list[str]` (pure, testable).
- [ ] **Step 1: Write the failing tests** (a fake runner records argv; nothing calls a real `docker`).
  - `test_docker_run_argv_hardening`: argv contains `--user 1000:1000`, `--read-only`, `--cap-drop ALL`,
    `--security-opt no-new-privileges`, `--pids-limit 1024`, `--memory 4g`, `--cpus 2`, `--network host`, the
    label, the image `agentic-sdlc-worker-java:dev`, and the command.
  - `test_docker_argv_has_no_secret_values`:
    - secret files hold known values; none of them, nor the run token, appears anywhere in argv;
    - every secret is a `:ro` mount under `/run/secrets/`;
    - `SDLC_LLM_API_KEY_FILE=/run/secrets/llm_api_key` is in `-e`.
  - `test_api_token_never_mounted`: with `git_api_token_file` set, argv has no mount of it and no `-e` naming it.
  - `test_launch_issues_token_and_writes_file`: the hash stored on the run equals the sha256 of the token file's
    content; the file mode is 0600 and the directory 0700.
  - `test_container_crash_fails_run`: the fake `docker wait` prints `137` → the run is `FAILED` with `worker
    container exited with code 137`; `docker rm` was called; the secrets dir is gone; capacity is back.
  - `test_shutdown_stops_containers`: two launched → `shutdown(False)` runs `docker stop -t 10` for both.
  - `test_create_app_picks_docker_launcher`: `launcher="docker"` → `app.state.launcher` is a `DockerLauncher`. The
    launcher is exposed on state for this test.
- [ ] **Step 2: Run** `uv run pytest tests/launcher/test_docker.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** The cache volume name is `sdlc-cache-<first 16 hex of sha256(repo url)>`, the same key
  as `repo_cache_dir`.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: Docker launcher with hardened worker containers`.

### Task 6: Acceptance in a container, docs

**Files:**
- Create: `tests/docker/test_docker_e2e.py`
- Modify:
  - `CLAUDE.md`: the commands `docker build`, `SDLC_LAUNCHER=docker`, and the `docker` tests; remove "Not yet built:
    worker image (M8)";
  - `docs/dev-setup.md` §7, rewritten: build, run with `SDLC_LAUNCHER=docker`, host network, cache volumes,
    checking secrets; and the deferrals;
  - `docs/architecture.md`:
    - §2 and §9: the internal API as built;
    - §12.3: host network in V1 dev; the egress allowlist and gVisor deferred;
    - §17: decisions 1, 3, 5, 6 and 7;
  - `docs/roadmap.md`: the M8 status (built; deferred: egress allowlist and proxy, gVisor, a dedicated network).
- Test: `tests/docker/test_docker_e2e.py`

**Interfaces:**
- Consumes: everything above. The dev Gitea (`dev/gitea_setup.py`) and `.env` settings for the Git token files.
- [ ] **Step 1: Write the test** (`@pytest.mark.docker` and `@pytest.mark.gitea`):
  - **Setup:**
    - a control plane on `127.0.0.1:8198` with `launcher=docker` and a SQLite DB;
    - `work_dir` in tmp; no LLM; Sonar off; `worker_image_tag="test"` (built by Task 4's fixture);
    - uvicorn in a thread.
  - **Run:**
    - register `http://localhost:3000/sdlc/spring-sample.git` as autonomous;
    - start a run and wait (≤ 15 min; the real Gradle build in the container downloads into the cache volume) for
      `DONE`.
  - **Checks:**
    - the PR exists on Gitea and `pr_url` is set;
    - `docker inspect` of the finished container (captured before removal by a test hook,
      `DockerLauncher.keep_containers=True`) has no secret value in `Config.Env` and no secret path outside
      `/run/secrets`;
    - `docker logs` contains no secret value;
    - no `log_line.text` contains a secret value;
    - the run's repository directory belongs to `os.getuid()`.
  - **Cleanup:** close the PR and delete the branch (as in `test_gitea_e2e.py`), remove the container.
- [ ] **Step 2: Run** `SDLC_DOCKER_TESTS=1 SDLC_GITEA_TESTS=1 uv run pytest -m docker -q -s`. Expected: PASS. Record
  the PR URL and the run time in the ledger. If the container cannot reach the network for Gradle (a host firewall),
  stop and ask.
- [ ] **Step 3: Docs** as listed.
- [ ] **Step 4: Run** `uv run pytest -q`, `uv run ruff check . && uv run ruff format --check . && uv run mypy app`, and
  `SDLC_GITEA_TESTS=1 uv run pytest -m gitea -q`. Expected: PASS.
- [ ] **Step 5: Commit:** `feat: end-to-end run in a Docker worker; docs for M8`.
