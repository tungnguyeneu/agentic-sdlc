# Agentic SDLC Platform (`agentic-sdlc`)

Web application that runs an automated, agent-driven **build pipeline** for application repositories:
issue or spec → plan + acceptance criteria → tests (red) → implementation → quality gates → review → Sonar → commit + PR,
with human approvals along the way. The platform is stack-agnostic: stack-specific tools live in **stack packs**
(architecture §3.1). V1 ships the Java / Spring Boot pack; Python and Angular packs come later. Keep Java specifics
inside the Java pack.

Read before any work:
- `docs/architecture.md` — the design. It is binding; propose changes before deviating.
- `docs/roadmap.md` — milestones. Work on **one milestone at a time**, in order.
- `docs/dev-setup.md` — local dev environment (Docker Compose: Postgres, Gitea, SonarQube).

## Stack
- Python 3.12+, `uv`, FastAPI, SQLAlchemy 2 + Alembic, Postgres (SQLite only in unit tests), pydantic v2,
  pydantic-settings, httpx, structlog, defusedxml, pytest, ruff, mypy.
- Agent engine: OpenHands Software Agent SDK (`openhands-sdk`, `openhands-tools`, MIT), used as a library inside the
  worker, with `LocalWorkspace`, always behind `sdlc_worker/agents/base.py::AgentRunner`. The Claude Agent SDK is not allowed.
- LLM: any provider the OpenHands SDK supports, configured only through settings (model name, base URL, key).
- Frontend: Angular 22, PrimeNG 21.1.10 (Aura theme; the last MIT release, pinned: architecture decision log),
  standalone components, signals + RxJS, Angular CLI, Monaco diff editor for diffs (loaded with `ngx-monaco-editor-v2`),
  Vitest unit tests, Playwright UI tests — in `web/`.
  Untrusted text (requests, comments, logs, artifacts) is rendered only by text interpolation, never as HTML.
- V1 runs in a dev VM with Docker, single user, **no login**. Keep the control plane bound to localhost or the
  VM's private network. The internal worker API still uses run-scoped tokens.
- Git host: Gitea (self-hosted, in Docker Compose for dev) through `ScmClient`; other hosts are later adapters.
- Layout: a uv workspace — `packages/contract` (`sdlc_contract`), `packages/control-plane` (`sdlc_control_plane`),
  `packages/worker-core` (`sdlc_worker`), `packages/worker-java` (`sdlc_worker_java`, found through the
  `agentic_sdlc.stacks` entry point). Tests in `tests/<package>/` and `tests/integration/`. Agent prompts are files:
  `prompts/common/<step>/` and the stack pack's `prompts/<step>/`.
- Worker runs as a local subprocess (dev) or in a Docker image per stack pack (V1: `worker-java` target, Temurin
  JDK). Control plane may run on the host.
- **V1 is a proof of concept without a sandbox** (architecture §12.1): use it only on the sample repository and
  non-sensitive repositories. The runner/sandbox design (§12.4) comes after the PoC; do not build it in V1.

## Commands
Keep this list in sync with what exists.
- `docker compose -f dev/compose.yaml up -d` — local Postgres, Gitea, SonarQube
- `uv sync` — install dependencies (Python 3.12, from `.python-version`)
- `uv run pytest` — tests (SQLite; the Postgres test is skipped)
- `SDLC_TEST_DATABASE_URL=postgresql+psycopg://sdlc:sdlc@localhost:5432/sdlc uv run pytest -m postgres` — Postgres tests
- `SDLC_JAVA_TESTS=1 uv run pytest -m java` — Java end-to-end gate tests on `samples/spring-sample` (JDK 21 from
  `SDLC_JAVA_HOME` or SDKMAN; needs Maven Central and Gradle downloads; a few minutes)
- `SDLC_JAVA_TESTS=1 SDLC_SONAR_TESTS=1 uv run pytest -m sonar` — Sonar gate against the local SonarQube (needs
  `SDLC_SONAR_URL` and `SDLC_SONAR_TOKEN_FILE`; a few minutes)
- `SDLC_LLM_TESTS=1 SDLC_JAVA_TESTS=1 SDLC_SONAR_TESTS=1 uv run pytest -m llm -s` — real-LLM end-to-end on the sample
  repo (needs the `SDLC_LLM_*` and `SDLC_SONAR_*` settings; costs money; a few minutes)
- `uv run python dev/gitea_setup.py` — create the dev Gitea admin, `sdlc/spring-sample`, the `sdlc-bot` user and
  the token files in `~/.config/agentic-sdlc/` (safe to run again)
- `SDLC_GITEA_TESTS=1 uv run pytest -m gitea` — human loop end to end against the dev Gitea: approvals through the
  API, push and a real PR; a follow-up job and mailbox messages on the same PR (needs `SDLC_GIT_TOKEN_FILE` and
  `SDLC_GIT_API_TOKEN_FILE`)
- `uv run ruff check . && uv run ruff format --check . && uv run mypy` — lint, format and types (all packages)
- `uv run pre-commit run --all-files` — all hooks (install once with `uv run pre-commit install`)
- `uv run alembic upgrade head` — migrations
- `uv run sdlc-control-plane` — control plane on `127.0.0.1:8100` (or `uv run uvicorn sdlc_control_plane.api.main:app
  --host 127.0.0.1 --port 8100 --reload`; never `0.0.0.0`). Runs use the `local` launcher by default: one
  `sdlc-worker` subprocess per run (`SDLC_LAUNCHER`, `SDLC_LAUNCHERS`, `launcher` per run)
- `uv run sdlc-worker --run-id <id> --control-plane <url> --token-file <file>` — the worker (what launchers start)
- `uv run python dev/contract_files.py --write` — regenerate `packages/contract/openapi.json` and `schemas/*.json`
  after changing the internal API or a contract type (a test fails until they match)
- `curl -X POST localhost:8100/api/work-items/1/messages -H 'content-type: application/json' -d '{"type":"info","body":"x"}'`
  — mailbox message (`info|instruction|pause|resume|cancel`); `POST /api/work-items/1/jobs` with `{"request_text":"x"}`
  queues a follow-up job (docs/dev-setup.md §5)
- Smoke test (control plane running): `curl -X POST localhost:8100/api/repositories -H 'content-type: application/json'
  -d '{"name":"s","url":"file:///tmp/s.git","autonomy_level":"autonomous"}'`, then `POST /api/runs` with
  `{"repository_id": 1, "request_text": "x"}` and `GET /api/runs/1` until `DONE` (supervised runs wait for
  `POST /api/approvals/{id}/decision`; see docs/dev-setup.md §5)
- `cd web && npm ci` — install the UI dependencies (Node 22.22+)
- `cd web && npx ng build` — build the UI into `web/dist/web/browser`; the control plane then serves it at
  `http://127.0.0.1:8100`
- `cd web && npx ng serve` — UI dev server on `http://127.0.0.1:4200` (proxies `/api` to `127.0.0.1:8100`)
- `cd web && npx ng test --watch=false` — UI unit tests (Vitest)
- `cd web && npx playwright install chromium && npm run e2e` — the M6 scenario through the browser, against a
  throwaway control plane on `127.0.0.1:8199` (`dev/ui_e2e_server.py`; no LLM, no Sonar, no Gitea)
- `docker build --target worker-java -t agentic-sdlc-worker-java:dev .` — Java worker image (multi-stage
  `Dockerfile`: `worker-java` with its prompts, `control-plane` without worker code)
- `SDLC_LAUNCHER=docker uv run sdlc-control-plane` — runs in hardened worker
  containers (`DockerLauncher`, host network in V1 dev; image tag from `SDLC_WORKER_IMAGE_TAG`, default `dev`)
- `SDLC_DOCKER_TESTS=1 uv run pytest -m "docker and not gitea"` — worker image checks (builds `:test`, ~1 min);
  add `SDLC_GITEA_TESTS=1` and drop `and not gitea` for the end-to-end run in a container on the dev Gitea

## Non-negotiable rules
1. **The worker never touches the database.** It talks to the control plane only through `ControlPlaneClient`
   over the internal HTTP API (`/internal/v1`, run token, contract header). The packages enforce it: the control
   plane and the workers share only `packages/contract` (`tests/test_architecture.py`).
2. **Orchestration is deterministic code.** LLMs never decide stage order, never decide gate outcomes.
   LLMs may only return validated JSON (task lists, failure classification, summaries).
3. **Gates are plain code** that parse tool reports (JUnit XML, Checkstyle XML, JaCoCo XML, Sonar results).
   Reports are untrusted input: parse XML with `defusedxml` and enforce size limits.
4. **Secrets.** DB credentials and the Git API token used for PR creation live only in the control plane.
   Per run, the worker receives a run-scoped API token, the LLM key and a repo-scoped Git write token as files.
   Never put secrets in environment variables, never log them, never write them into git config, never put them in
   prompts.
5. **All human waits go through `wait_for_human()`** (blocks in V1, suspends in V2).
6. **Stages are restartable:** inputs come from files / API, outputs are files + reports. No hidden in-memory state
   between stages. After every stage, record a verified checkpoint commit SHA (architecture §11).
7. **Worker code owns checkpoint commits and pushes**, never the agent. Git run by worker code always uses
   `-c core.hooksPath=/dev/null`. The pre-push gate (architecture §12.2) runs before every push.
8. **Per-stage path allowlists** are enforced twice: agent-side checks on every action (security analyzer /
   tool wrappers) and a `git diff` gate.
9. Keep these interfaces stable: `AgentRunner`, `RunLauncher`, `Workspace`, `ControlPlaneClient`, `ScmClient`,
   `Gate`, `StackPack`. Core code never hard-codes a stack's tools, paths or file names.
10. **Use only the OpenHands SDK as a library.** Do not use OpenHands' Docker runtime or agent-server (the worker
    already is the container; no Docker-in-Docker), and do not use OpenHands platform features (automations, cloud,
    Agent Canvas). Never call `conversation.execute_tool()` directly: it bypasses the security analyzer and
    confirmation policy.

## Conventions
- Type hints everywhere; `mypy --strict` on every package (`packages/*/src`).
- Every gate parser has unit tests with fixture reports in `tests/fixtures/`.
- One milestone per branch; small commits.
- When a design decision changes, update `docs/architecture.md` and add a line to its decision log.
- Ask before adding a new dependency or a new external service.
