# Split the control plane and the worker (sub-project A) — design

Status: draft for review, 2026-12-01.

## Goal

Make the control plane and the worker two independent programs that share only a language-neutral contract, so
that each worker type (one per stack now, specialised workers later) is built and shipped on its own image, and so
that the control plane could later be rewritten (for example Java / Spring AI with the Angular UI) without touching
the workers. Everything a worker needs comes from git and its image: the target is unattended operation on
Kubernetes.

## Decisions (from the brainstorming)

- One git repository, a uv workspace with separate packages (not two repositories).
- The control plane depends on the contract only. It never imports worker code.
- The in-process worker mode is removed. A run's worker is a separate process that talks HTTP: `local`
  (subprocess, dev) or `docker` (one container per run); `k8s` comes with sub-project E.
- The launcher is chosen per run, with a server default. No per-repository default.
- Prompts are files: shared ones at `prompts/common/` at the repository root, stack ones in the stack package.
  Both are in git and baked into the worker image.
- Package names: `contract`, `control-plane`, `worker-core`, `worker-java`.

## 1. Packages and dependency direction

```
agentic-sdlc/                    root pyproject.toml: [tool.uv.workspace] members = ["packages/*"]
  packages/
    contract/        sdlc_contract        depends on: pydantic only
    control-plane/   sdlc_control_plane   depends on: contract
    worker-core/     sdlc_worker          depends on: contract
    worker-java/     sdlc_worker_java     depends on: worker-core, contract
  prompts/common/    shared prompt files (section 4)
  web/               the UI, served by the control plane (unchanged)
```

Rules, enforced by each package's dependencies and by the architecture test:

- `sdlc_control_plane` imports nothing from `sdlc_worker*`.
- `sdlc_worker` and `sdlc_worker_java` import nothing from `sdlc_control_plane`.
- `sdlc_worker` imports no stack package; stacks are found through the entry-point group `agentic_sdlc.stacks`.

### Module moves

| Today | Package |
|---|---|
| `app/core/states.py`, the data types of `app/core/human.py` and `app/core/mailbox.py`, `app/core/repo_config.py`, `app/core/validation.py`, `app/worker/client.py` (`ControlPlaneClient`, `JobSpec`, `StageReport`), `app/worker/wire.py`, `RunEnded`, `app/agents/plan.py` (`PlanDoc`), `app/agents/secrets.py` | `contract` |
| `app/api`, `app/db` (models, Alembic), `app/core` services (runs, approvals, mailbox service, queue, sweeps, settings, clock), `app/launcher` (docker, plus the new local launcher), `app/scm` | `control-plane` |
| `app/worker` (pipeline, agent stages, gating, publish, human waits, HTTP client, wiring), `app/agents` (OpenHands runner, profiles, tools, policy, events, triage, review), `app/gates`, `app/workspace`, the `StackPack` protocol and registry | `worker-core` |
| `app/stacks/java.py` | `worker-java` |

Removed: the in-process launcher and client (`app/launcher/inprocess*.py`), `run_inline`, `python -m
app.worker.main`, idle worker reuse (`SDLC_WORKER_IDLE_S`, `with_idle_reuse`) and `POST /internal/runs/{id}/next`.
The internal API calls the control-plane services directly instead of going through the in-process client.

The worker gets its own `WorkerSettings` and stops importing the control plane's `Settings`:

- command-line options: `--run-id`, `--control-plane`, `--token-file`;
- non-secret `SDLC_*` variables: LLM model, base URL and token costs, Git bot user name, Sonar URL and edition, work
  directory, command timeouts;
- secrets by file path only: LLM key, Git push token, Sonar token. The Git API token (PR creation) stays with the
  control plane.

## 2. Contract and launchers

### Contract

- The internal worker API moves to `/internal/v1/runs/{id}/...` with today's endpoints: job, stage start and finish,
  logs, heartbeat, artifacts, finish, human requests and replies, messages and settle, pause, PR.
- The worker sends its contract version (`X-SDLC-Contract: 1`) on every call. The control plane answers `426` to a
  major version it does not support.
- `packages/contract` holds the pydantic models and, generated from them and checked in, `openapi.json` (internal
  API) and `schemas/*.json` (`JobSpec`, `StageReport`, human request and reply, `MailMessage`, `PlanDoc`,
  `RepoConfig`). A test regenerates both and fails on any difference. A future control plane in another language
  generates its types from these files.
- The public API (UI, later the operator MCP server) is not part of the contract: it belongs to the control plane.

### Per-run launcher

- New column `run.launcher` (`local` | `docker`), Alembic migration `0007`. Existing rows get `docker`.
- `POST /api/runs` and `POST /api/work-items/{id}/jobs` accept an optional `launcher`. Default: `SDLC_LAUNCHER`.
  Allowed values: `SDLC_LAUNCHERS` (comma-separated). An unknown or disabled value is refused with `422`. The run
  page shows the launcher.
- The dispatcher hands each run to its launcher; `max_parallel` stays one global limit.
- `LocalLauncher` (dev) runs `sdlc-worker --run-id N --control-plane <url> --token-file <run dir>/token` as a
  subprocess of the control plane. The command is a setting (default: the `sdlc-worker` script of the dev
  environment). The run directory is `0700`, the token file `0600`, both removed when the run ends. The environment
  carries non-secret `SDLC_*` settings only. Stopping the control plane terminates its local workers; their runs
  become `INTERRUPTED` through the existing recovery.
- `DockerLauncher` keeps its hardening and picks the image per stack: `agentic-sdlc-worker-{stack}:{tag}`.
- `sdlc-worker` loads every installed stack through `agentic_sdlc.stacks` and uses the one named by `JobSpec.stack`;
  a missing stack fails the run with a clear error.

## 3. What goes where; images

- `worker-core`: pipeline (`_RunLoop`), agent stages, gating, publish (squash, pre-push gate, push), human waits,
  `HttpControlPlaneClient`, the OpenHands runner and its tools and policy, gates and parsers for the common formats
  (JUnit XML, JaCoCo and Cobertura XML, Checkstyle XML and SARIF), diff and plan gates, the Sonar gate (scanner
  command from the pack), workspace (git, checkpoints, squash), the `StackPack` protocol, pack discovery, the prompt
  loader (section 4), the `sdlc-worker` CLI (replaces `app.worker.container`), `WorkerSettings`.
- `worker-java`: `JavaPack` (detection, Gradle and Maven commands, path layout and allowlists, protected and
  dependency files, stub body, red-gate convention), its prompts, the entry point
  `agentic_sdlc.stacks: java = sdlc_worker_java:JavaPack`.
- `control-plane`: API, DB and Alembic, services, launchers, `ScmClient` (Gitea), settings, serving `web/dist`.

One multi-stage `Dockerfile`:

- `base`: Python 3.12, uv, `contract`, `worker-core`, `prompts/common`.
- `worker-java`: `base` + JDK 21 + Gradle/Maven setup + `worker-java` (with its prompts). Tag
  `agentic-sdlc-worker-java:<tag>`.
- `control-plane`: Python, `contract`, `control-plane`, the built `web/dist`. No JDK, no worker code. Tag
  `agentic-sdlc-control-plane:<tag>`.

Tooling: one `uv.lock` at the root; tests under `packages/<name>/tests`; ruff and `mypy --strict` on every package;
the root `pytest` runs every package's tests.

## 4. Prompts as files

```
prompts/common/<step>/                     shared by every stack (repository root)
packages/worker-java/prompts/<step>/       Java
  profile.yaml   tools, max_iterations, version
  system.md      role prompt
  task.md        template: ${request} ${plan} ${plan_schema} ${paths} ${previous} ${feedback} ${build} ...
  rules/*.md     extra rules
```

Steps: `plan`, `tests`, `implement`, `review`, `triage`.

- Order for one step: `prompts/common/<step>/` first, then the stack's `prompts/<step>/`. A stack `profile.yaml`,
  `system.md` or `task.md` replaces the common one; `rules/*.md` from both are appended to the system prompt, common
  first, each in name order.
- Templates use `string.Template` (`${name}`): no code runs from a prompt file. The variables per step are a fixed
  list in `worker-core`. An unknown placeholder, or a step with no `profile.yaml`, `system.md` or `task.md` after
  both layers, fails the worker at start and fails a test.
- The task prompts built in Python today (`plan_prompt`, `tests_prompt`, `implement_prompt`, `review_prompt`)
  become `task.md` templates; today's role prompts and profiles become `system.md` and `profile.yaml`. Both start in
  `prompts/common/`; Java-only text moves to `packages/worker-java/prompts/`.
- Every run logs the prompt files it used with their sha256, so a result can be traced to its prompts.
- The `docker` image contains `prompts/common` and its stack's folder; the `local` worker reads both from the
  checkout. A prompt change reaches Docker workers with an image rebuild.
- Prompt files and rules are never part of a target repository; per-repository rules are out of scope.

## 5. Constraints for Kubernetes (goal of sub-project E)

A keeps these true so that E only adds a launcher and a chart:

- A worker needs nothing from a host path in production: code, stacks and prompts come from its image.
- Workers and the control plane share no files: artifacts, logs and reports go through the internal API.
- Secrets reach workers as files (Docker mounts today, a Secret per run on k8s), never as environment variables.
- `SDLC_CONTROL_PLANE_URL` is the only address a worker needs.
- Images carry a version tag (git SHA or release), not only `dev`; the tag is a launcher setting.
- Run state lives only in the database: a restarted control plane recovers its runs as today.

## 6. Migration order

One branch; the full suite is green after every step.

1. Merge `follow-up-context` into `main` first.
2. Root uv workspace and `contract`: move the shared modules, rewrite imports with a script.
3. `worker-core` and `worker-java`: move code, `WorkerSettings`, `sdlc-worker` CLI, the stack entry point; the
   worker stops importing the control plane.
4. `control-plane`: move code; delete the in-process launcher, client, `run_inline`, idle reuse and `/next`; add
   `LocalLauncher`, `run.launcher` and migration `0007`, the API field, `/internal/v1`, the version header.
5. Contract files (`openapi.json`, `schemas/*.json`) and the drift test.
6. Prompts as files: loader, `prompts/common/`, `packages/worker-java/prompts/`, placeholder check, prompt hashes
   in the run log.
7. Tests per package; the architecture test checks the dependency rules; control-plane tests drive the internal API
   with a fake HTTP worker; Playwright, Gitea and Docker end-to-end tests use the `local` and `docker` launchers.
8. `Dockerfile` targets; docs: `docs/architecture.md` (packages, contract, launchers, prompts, decision log),
   `docs/dev-setup.md`, `CLAUDE.md` (commands; rule 1 becomes "HTTP only"), `docs/roadmap.md`.

## 7. Done when

- The architecture test proves the dependency rules of section 1.
- The contract files match the models (drift test).
- Unit tests, ruff, format, mypy, UI tests, Playwright (`local`), the Gitea end-to-end test and the Docker tests
  (`docker`) pass.
- A real run on `spring-sample` with `local` and another with `docker` reach the pre-PR approval and push to Gitea.
- Every agent stage reads its prompts from files, and the run log lists them with hashes.

## 8. Risks

- Import churn over about 300 files: scripted, checked by the architecture test and mypy.
- End-to-end tests start subprocesses and get slower; the unit suite stays fast.
- Removed features: idle worker reuse and in-process runs; dev commands change.
- Migration `0007` sets `launcher = 'docker'` on existing rows and has a downgrade.

## 9. Out of scope

Pipeline definitions and specialised workers (B), Python and Angular packs (C), the operator MCP server (D), the
k8s launcher and Helm chart (E), the scheduler, a control plane in another language.

## Appendix: decisions for later sub-projects

Order: A, then B, then E, then D (it may move earlier: it needs only the public API), then C.

- **B. Pipeline definitions and specialised workers.** A worker type declares its steps, prompts, path rules and
  gates as data. Images stay one per stack; a specialised pipeline runs in its stack's image, with prompts under
  `packages/worker-<stack>/prompts/<pipeline>/<step>/`. First: Java coverage remediation started from the UI.
  Remediation jobs start from the base branch with a target (for example "coverage >= 80% in package X"), have their
  own gates (coverage must rise and only tests may change; Sonar issues must fall and existing tests stay unchanged)
  and open their own work item and PR. Triggers: a human (UI, MCP) and, after that, a scheduler in the control
  plane (cron per repository, or a failing gate on the base branch). A feature run never hands work to a
  remediation job.
- **D. Operator MCP server.** Claude Code or OpenCode drive the control plane through an MCP server over the public
  API: repositories, runs, follow-ups, mailbox, artifacts, status. The operator may answer approvals, questions and
  escalations when it can judge them; it leaves the rest pending for the human. Its decisions are recorded with the
  actor `operator:<client>`. Needs the `mcp` Python SDK (to be approved when D is specified).
- **E. Kubernetes.** `K8sJobLauncher` (one Job per run, the stack's image, a Secret per run mounted as files),
  Helm chart for the control plane and Postgres, image builds and pushes in CI, NetworkPolicies.
- **C. Python and Angular packs.** `packages/worker-python`, `packages/worker-angular`, each with its image and
  prompts.
