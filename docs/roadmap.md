# Roadmap — Agentic SDLC Platform — V1 (build pipeline)

Work one milestone per branch. Each milestone ends with tests green, lint clean, and a short demo note in the PR.
A sample Spring Boot repository (Gradle, JUnit 5, JaCoCo, Checkstyle) lives in `samples/spring-sample/`
and is used for end-to-end tests from M3 onward.

**V1 is a proof of concept.** M0–M5 prove the concept: from a written spec, agents produce a reviewed change with green
gates on the sample repo. Review the results (quality, cost, gate loops) before investing in M6–M9.
V1 has no sandbox (architecture §12.1): use it only on the sample and non-sensitive repositories.

## M0 — Skeleton
- Repo layout (`app/api, core, agents, gates, scm, workspace, stacks, launcher, worker, db`, `web/`,
  `tests/`, `docs/`).
- `uv` project, ruff, mypy, pytest, pre-commit; FastAPI app with `/healthz`; pydantic-settings config.
- Postgres + Alembic baseline migration.
- `dev/compose.yaml` (Postgres, Gitea, SonarQube, ports on 127.0.0.1) and `.env.example`, as in `docs/dev-setup.md`.

Done when: `uv run pytest` and lint pass; app starts; migration runs.

## M1 — Runs, state machine, queue
- Data model (architecture §8): repository, work_item, job, run, stage_result, gate_result, artifact, audit_event.
- Run state machine (§10) with transitions validated in one service.
- DB queue (`SELECT … FOR UPDATE SKIP LOCKED`), heartbeat, startup recovery (`INTERRUPTED`).
- `ControlPlaneClient` protocol + in-process implementation; `RunLauncher` + `InProcessLauncher`.
- Public API: create repository, create run (job), get run, list runs. Dummy stages that just log.

Done when: a run created via API goes through dummy stages to `DONE`; state is fully in the DB.

## M2 — Workspace and Git
- `Workspace` interface: clone, create run branch, checkpoint commit, reset to checkpoint, diff, push — git always with
  `-c core.hooksPath=/dev/null`.
- Diff gate: path allowlist / protected files, history-rewrite check (last checkpoint is an ancestor of `HEAD`),
  no symlinks outside the repo, no `.gitmodules` / `.gitattributes` / CI file changes.
- `ScmClient` for Gitea (create/update PR) — used only by the control plane. Until M6, tests may use a local bare
  repository as the remote.

Done when: a run clones the sample repo, makes a checkpoint commit per dummy stage, records SHAs; a history rewrite
and a forbidden path are both rejected in tests.

## M3 — Gates
- `StackPack` interface (architecture §3.1) and the Java pack; gates are generic and take commands, paths and report
  formats from the pack.
- Build gate (Gradle and Maven wrappers, timeouts, captured output).
- Checkstyle (check-only), JaCoCo diff coverage on the changed lines of the verified diff.
- Parsers (JUnit XML, Checkstyle XML, JaCoCo XML first; Cobertura, lcov and SARIF when a second pack needs them)
  with `defusedxml`, size limits and fixture-based unit tests; `feedback-N.md` generator.
- Retry caps, global budget, `ESCALATED`.

Done when: on the sample repo, gates pass on main and produce correct feedback on a deliberately broken branch.

## M4 — Agents: plan, tests (red), implement
- `AgentRunner` with the OpenHands SDK (`Conversation` + `LocalWorkspace`); `AgentProfile` YAML; per-stage tool sets.
- Path/command allowlist checked before every action (security analyzer + confirmation policy, or wrapped tools;
  verify the chosen mechanism with a test that a forbidden write is blocked).
- Event callbacks streamed to the control plane; LLM via provider settings, key read from a file.
- Stages: plan with acceptance criteria (schema gate), tests with stubs (red gate: every new test fails, only with an assertion
  error or `UnsupportedOperationException`), implement loop with gates from M3; optional formatter post-step.
- Dependency changes: implementer may edit dependency declarations; build-file diffs are flagged for the pre-PR
  approval (no automated check in V1).
- Token/cost accounting per stage.

Done when: from a written spec, the sample repo gets a feature implemented with green gates (no human steps yet).

## M5 — Review and Sonar
- Reviewer agent (fresh, read-only) returning validated JSON findings; routes back to implement.
- Sonar gate (architecture §5.1): scan on the local Community server, read issues through the Web API, fail on any
  open issue on changed lines; `SDLC_SONAR_EDITION` switch with the Enterprise branch parameters stubbed.
- Coverage parity with Sonar: the scan imports the same JaCoCo XML the coverage gate reads
  (`sonar.coverage.jacoco.xmlReportPaths`, path from the stack pack), so Sonar never shows "0% coverage" on the PR;
  the coverage threshold must stay at or above the Sonar quality gate's new-code coverage (Sonar way: 80%, ours: 90%);
  optional branch coverage in the coverage gate (JaCoCo `mb`/`cb`), since Sonar counts conditions too.
- Optional failure triage call.

Done when: a full run reaches "ready for PR" with review and Sonar green.

## M6 — Human in the loop
- `approval_request`, `wait_for_human()`, approvals at plan and pre-PR, optional tests approval.
- `ask_human` tool; escalation actions (hint + retry, resume after manual fix, abort).
- Change requests with re-entry stage and downstream invalidation; versioned artifacts; audit; approval expiry.
- Human commits on the run branch: fetched by worker code and checked by the same diff gates.
- Push by worker code (repo-scoped token via `GIT_ASKPASS`, pre-push gate with secret scan); PR creation by the
  control plane.

Done when: a run pauses at plan, a change request re-runs planning, approval continues to a real PR.

Status (2026-12-01): built and proven by automated tests, including one against the dev Gitea
(`SDLC_GITEA_TESTS=1 uv run pytest -m gitea`: change request, approvals through the public API, real PR). The
human-driven run is done by the user later. Deferred: the PR-writer agent (the PR text is a template), notifications
(email/webhook), Maven-specific human-commit checks.

## M7 — Web UI (Angular)
- Angular app in `web/`, built with Angular CLI and served as static files by the control plane.
- Runs list, run page (stage timeline, live logs via SSE wrapped in an RxJS Observable, gate results, coverage, Sonar issues).
- Approval screens with Monaco diff, inline comments, re-entry choice, build-file changes highlighted; pending-approvals
  inbox; settings per repo.
- No login in V1 (single user, dev VM).

Done when: the M6 scenario can be driven entirely from the browser.

Status (2026-12-01): built. A Playwright test drives the whole M6 scenario through the UI in Chromium against a
throwaway control plane (`cd web && npm run e2e`); the real Gitea PR stays covered by
`SDLC_GITEA_TESTS=1 uv run pytest -m gitea`.

UI redesign (2026-12-01): built. Top bar, Overview home page, run page with a stage stepper and filterable log,
approval page with a sticky decision panel, New run with repository cards and expected approvals, work item page with
jobs, mailbox and follow-up (spec: docs/superpowers/specs/2026-12-01-web-ui-redesign-design.md).

## M8 — Docker worker
- Multi-stage Dockerfile: `control-plane`, a shared base layer (Python + git + OpenHands SDK), and `worker-java`
  (base layer + Temurin JDK); no Docker inside. The launcher picks the image from the stack pack.
- Secrets as files under `/run/secrets/`, never env vars; secret value scan on log batches and the pre-push diff.
- HTTP `ControlPlaneClient`, internal API (§9), run-scoped tokens, `DockerLauncher`.
- Container hardening and egress allowlist; per-repository cache volumes; optional gVisor runtime (measure build
  slowdown).

Done when: the same end-to-end run works in a container and no secret appears in the container env or logs.

Status (2026-12-01): built. The end-to-end test runs the sample repository on the dev Gitea in a worker container
(real Gradle gates, a real PR) and checks `docker inspect`, `docker logs` and the stored run logs for secret values
(`SDLC_DOCKER_TESTS=1 SDLC_GITEA_TESTS=1 uv run pytest -m docker`). Deferred by decision: the egress allowlist and
proxy, a dedicated worker network (V1 dev uses `--network host`), gVisor.

## M9 — Work items, follow-up jobs, mailbox
- Several jobs per work item, one active writer per branch, PR updated per job.
- Mailbox (`info`, `instruction`, `pause`, `resume`, `cancel`) with delivery between stages and between agent turns.
- Idle worker reuse for the next job on the same branch (never across work items).

Done when: a follow-up job and an `info` message during implementation are both applied to the same PR.

Status (2026-12-01): built. On the dev Gitea (`SDLC_GITEA_TESTS=1 uv run pytest -m gitea`), a follow-up job updates
the first job's PR (one section per job, two commits on the branch). While it waits at the pre-PR approval, an
`info` note and an `instruction` arrive: the instruction re-enters Implement, the Implement stage gets the note, and
both are applied and listed in the PR. `info` delivery into a running agent between turns is tested with the SDK's
scripted LLM, not yet with a real model. Idle reuse works for in-process workers (off by default); worker containers
run one run.

## After V1 — sub-projects (spec: docs/superpowers/specs/2026-12-01-control-plane-worker-split-design.md)
Order: A, B, E, D, C (D may move earlier: it needs only the public API).

### A — Control plane and worker split
- uv workspace: `contract`, `control-plane`, `worker-core`, `worker-java`; the control plane and the workers share
  only the contract (`tests/test_architecture.py`).
- Internal API under `/internal/v1` with a contract header; checked-in OpenAPI and JSON Schemas.
- Launcher per run: `local` (subprocess) or `docker`. In-process workers and idle reuse removed.
- Agent prompts as files: `prompts/common/<step>/` and the stack's `prompts/<step>/`, hashed in each run's log.

Status (2026-12-01): built.

### B — Pipeline definitions and specialised workers
A worker type declares its steps, prompts, path rules and gates as data; a specialised pipeline runs in its stack's
image. First: Java coverage remediation started from the UI, with its own gates, work item and PR.

### E — Kubernetes
`K8sJobLauncher` (one Job per run, a Secret per run mounted as files), Helm chart, image builds in CI,
NetworkPolicies.

### D — Operator MCP server
Claude Code or OpenCode drive the control plane over the public API and may answer approvals they can judge
(actor `operator:<client>`).

### C — Python and Angular packs
`packages/worker-python`, `packages/worker-angular`, each with its image and prompts.

## Later (not V1)
- `ScmClient` adapters for Bitbucket, GitHub, GitLab.
- OIDC login, multiple users, roles, optional four-eyes approvals.
- Optional BDD per repository (Gherkin in the plan stage, run by the stack pack's BDD tool).
- Python and Angular stack packs (sub-project C): parsers (Cobertura, lcov, SARIF), dependency checks, sample
  repositories for end-to-end tests.
- Sandbox (architecture §12.4): first `runner` / `sandbox` users in one container with an exec service and a trusted
  repository fed by verified bundles; then a separate sandbox container with its own network and gVisor; LLM key
  held by a gateway. Required before sensitive repositories.
- Automated "dependency declarations only" check on build-file diffs.
- Suspend/resume from checkpoints (PVC or re-clone of the run branch); worker and sandbox as separate pods (after E).
- Second `AgentRunner` adapter (LangChain Deep Agents) and a bake-off against OpenHands on 10–15 real tickets with the
  same model: cost per green PR, steps per stage, gate loops, escalations, human change requests.
- PIT mutation-testing gate; AST check of stub bodies if the red gate proves insufficient; import PR review comments
  as change requests.
- Other SDLC phases and role agents (architecture §15).
