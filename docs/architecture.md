# Architecture — Agentic SDLC Platform (`agentic-sdlc`) — V1: build pipeline

## 1. Goal and scope
Automate the **build phase** of the SDLC for application repositories: from an issue or spec to a reviewed
pull request, using coding agents for the creative work and deterministic
code for orchestration and quality gates, with humans approving key steps. The platform is stack-agnostic (§3.1): V1 supports Spring Boot / Java
repositories (Gradle or Maven); Python and Angular repositories follow as new stack packs.

V1 runs in a dev VM with Docker, for a single user, without login.

In scope for V1 (proof of concept): the build pipeline, human-in-the-loop, web UI, Docker worker (no sandbox),
several jobs per branch/PR, mailbox.
Out of scope for V1 (see section 15): stack packs other than Java, other SDLC phases, role agents beyond the build phase, Kubernetes launcher,
runner/sandbox isolation (§12.4).

## 2. Overview

```
Browser ────────► CONTROL PLANE (FastAPI, one process)
                   ├─ Web UI + public API + SSE live logs
                   ├─ Run queue (Postgres, SKIP LOCKED) + state machine
                   ├─ Approvals, mailbox, audit
                   ├─ Secrets: DB, Git API token (PRs); issues per-run secrets to workers
                   ├─ Internal API for workers (run-scoped tokens)
                   └─ RunLauncher ──► WORKER CONTAINER (one per run, image per stack pack)
                                       ├─ Workspace: clone, branch, checkpoints, diff, push
                                       ├─ Agent sessions (one per stage, OpenHands SDK)
                                       ├─ Gates: build, lint, coverage, sonar, path allowlist
                                       └─ Reports + logs → control plane API
External: LLM API/gateway, Git host (Gitea), local Sonar, package registry or mirror (e.g. Maven Central, Nexus)
```

- **Control plane** owns the database and all state transitions. It serves the built Angular UI (`web/`) at `/`
  with an SPA fallback; the UI uses only the public API and follows a run's logs over Server-Sent Events.
- **Worker** executes one run. It has no DB access. It receives its per-run secrets as files.
- **RunLauncher** implementations, chosen per run (`run.launcher`): `LocalLauncher` (dev, an `sdlc-worker` subprocess), `DockerLauncher` (V1),
  `K8sJobLauncher` (later).
  The launcher picks the worker image from the repository's stack pack.
- `Workspace` interface (worker side): clone, run branch, checkpoint commit, reset, diff, push. After the PoC it
  splits into a sandbox-side `Workspace` and a runner-side trusted repository (§12.4).

## 3. Pipeline (build phase)

The pipeline is the same for every stack. The table shows the Java pack's tools and paths; other packs map each stage
to their own (§3.1).

| # | Stage | Done by | Allowed writes | Gate (plain code) |
|---|---|---|---|---|
| 1 | Plan | Planner agent | `.sdlc/` | Plan valid (tasks + acceptance criteria, schema check); **human approval** |
| 2 | Tests (red) | Test-writer agent | `src/test/**`, stubs in `src/main/**` | Compiles; every new test fails, and only with an assertion error or `UnsupportedOperationException` |
| 3 | Implement | Implementer agent | `src/main/**`, dependency declarations in `build.gradle*` / `pom.xml`, `README.md`, `docs/**` | Path allowlist on `git diff`; build-file changes flagged for the pre-PR approval |
| 4 | Build + tests | Code (`./gradlew` / `./mvnw`) | — | All tests green (JUnit XML) |
| 5 | Style | Code (Checkstyle, check-only) | — | Zero violations |
| 6 | Coverage | Code (JaCoCo, diff coverage) | — | Changed lines covered ≥ configured threshold (default 90%) |
| 7 | Review | Reviewer agent, fresh context, read-only | — | No blocking findings and no acceptance criterion not met (`submit_review` JSON) |
| 8 | Sonar | Code (scan on the configured SonarQube, §5.1) | — | Zero open issues on changed lines |
| 9 | Commit + PR | Code (worker pushes, control plane creates PR); PR text by agent | — | **Human approval** before push and PR creation |

Rules:
- Failures at 4–8 write `feedback-N.md` (failing tests, violations, uncovered lines, review findings, Sonar issues)
  and loop back to **Implement**. After every code change, gates re-run from stage 4 (cheapest → slowest).
- Retry cap per gate (default 3) and a global iteration budget (default 6), plus token/cost and wall-clock budgets.
  When a cap is hit → `ESCALATED` (human).
- Agent stages have their own checks and retry themselves: the plan schema gate (`.sdlc/plan.json`, `PlanDoc`) sends
  the run back to Plan, the red gate back to Tests, each with `feedback-N.md` and its own retry cap (`plan`,
  `tests`, default 3) under the same global budget.
- **Red gate.** Before the test writer runs, worker code runs the pack's test command on the checkpoint and records
  every test's outcome (cached per checkpoint SHA in the state directory). Afterwards it runs again. New tests are the
  ids the baseline did not have. It fails when there is no new test, when a new test passes or is skipped, when a
  new test fails with an exception outside the pack's list (Java: `AssertionError`, `AssertionFailedError`,
  `MultipleFailuresError`, `UnsupportedOperationException`), or when a test that passed in the baseline now fails,
  was removed or is skipped. A baseline run that does not complete (timeout, broken build) fails the stage and is
  never cached.
- Optional failure triage (`optional_gates.triage`): when the **build gate** (stage 4) fails, a small LLM call
  classifies the failure as `impl_bug | test_bug | spec_ambiguity | env_issue` (validated JSON). Code routes:
  `impl_bug` → Implement (the reason goes into the feedback); the others → `ESCALATED` (human routes come with M6).
  Invalid output or an error means the usual routing. A failed red gate is not triaged: it retries Tests.
- **Review (stage 7).** A fresh, read-only reviewer (no write paths, no `run_command`) gets the request, the plan, the
  changed paths and the diff against the run base (capped at 100,000 characters) in its prompt, and answers through
  the `submit_review` tool: a verdict (`met | not_met`, evidence) for exactly the plan's acceptance-criteria ids and a
  list of findings (`blocking | suggestion`). Code fails the stage on any blocking finding or criterion not met and
  routes back to Implement; suggestions are information only. A reviewer that finishes without submitting gets one
  fresh retry, then the stage fails.
- **Stubs (stage 2).** The test writer may add classes and methods in `src/main/**` so that tests compile, with bodies
  that throw `UnsupportedOperationException`. This is enforced by the red gate, not by a code check: if a stub holds
  real logic, some new tests pass and the gate fails. An AST check of stub bodies (e.g. tree-sitter-java) is a later
  option if needed.
- **Formatter.** If the repository configures a formatter (e.g. Spotless), it runs as the last step of Tests and of
  Implement (code, not agent), so gates see formatted code and Implement's run never reformats protected test
  sources. Stage 5 never changes code.
- **Dependencies.** The implementer may add, remove or change dependency declarations. New dependencies resolve only
  through the configured package registry or mirror (egress allowlist). V1 has no automated check that build-file changes are dependency
  declarations only: build-file diffs are highlighted in the mandatory pre-PR approval and reviewed by a human.
  An automated check is a later option.
- Protected files during Implement: `src/test/**`, `build.gradle*` / `pom.xml` (except dependency
  declarations), `settings.gradle*`, Gradle/Maven wrapper files, checkstyle config, JaCoCo config,
  `sonar-project.properties`, `.sdlc/config.yaml`, CI files (`Jenkinsfile`, pipeline YAML), `.gitattributes`,
  `.gitmodules`.
- Later option: PIT mutation testing on changed classes as an extra gate.
- No BDD in V1: acceptance criteria live in the plan, and the test writer turns each one into tests. Optional BDD
  (Gherkin scenarios + the stack's BDD tool) is a later per-repository option (§15).

### 3.1 Stack packs
The platform is stack-agnostic. Everything that depends on the technology stack lives in a **stack pack**; the
control plane, worker, pipeline, gates and human-in-the-loop code are shared. V1 ships the Java / Spring Boot
pack only. Adding a stack means a new pack and a new worker image, with no change to the core.

A stack pack (`StackPack` interface) provides:
- the **worker image** for that stack (shared base layer + the stack's toolchain);
- **detection** (e.g. `build.gradle*` / `pom.xml`, `pyproject.toml`, `angular.json`);
- **commands** for each code stage: build, tests, lint, coverage, optional formatter, Sonar scan;
- **report formats** and which generic parser reads them;
- **path layout**: source and test paths, used to build the stage allowlists;
- **protected files** and **dependency files** (build-file changes are flagged for human review);
- the **not-implemented convention** used by stubs and the red gate;
- **agent profiles and skills** for the stack;
- the **package registry** settings (Maven Central, PyPI, npm, or a mirror of them).

| | Java / Spring Boot (V1) | Python (later) | Angular (later) |
|---|---|---|---|
| Build + tests | `./gradlew` / `./mvnw`, JUnit 5 | `uv`, pytest (`--junitxml`) | `npm ci`, Jest or Karma with JUnit reporter |
| Lint | Checkstyle | ruff, mypy | ESLint |
| Coverage | JaCoCo XML | coverage.py (Cobertura XML) | Istanbul (Cobertura XML or lcov) |
| Dependency files | `build.gradle*`, `pom.xml` | `pyproject.toml`, `uv.lock` | `package.json`, `package-lock.json` |
| Stub body | `throw new UnsupportedOperationException()` | `raise NotImplementedError` | `throw new Error('Not implemented')` |
| Mirror | Maven proxy | PyPI proxy | npm proxy |

Gate code stays generic by reading a small set of common formats: JUnit XML (tests), JaCoCo or Cobertura XML or lcov
(coverage), Checkstyle XML or SARIF (lint). A pack adds a parser only when its tool cannot emit one of these.
Package install scripts (e.g. npm lifecycle scripts) are untrusted code, like any build.

## 4. Agents
- **One agent session per stage** (planner, test writer, implementer, reviewer, PR writer). Fresh context for review.
- The implementer session may be reused across loop iterations; restart it with a summary when context grows.
- Interface (synchronous: `Conversation.run()` blocks and the worker runs one stage at a time):
  ```python
  class AgentRunner(Protocol):
      def run(self, profile: AgentProfile, prompt: str, workdir: Path,
              on_event: Callable[[AgentEvent], None],
              session_id: str | None = None) -> AgentResult: ...
  ```
  `AgentResult` carries the status (`finished | max_iterations | stuck | error`), the finish message and the token
  usage and cost. Anything but `finished` fails the stage (`agent stopped: <status>`).
- `AgentProfile` (`profile.yaml` per step in `prompts/common/<step>/` or the stack's `prompts/<step>/`, versioned): role, version, tools, max iterations,
  optional model. Write paths, protected paths and allowed commands are bound at run time from the stack pack, so
  stack paths stay in the pack. Skills directories come later.
- **Engine: OpenHands Software Agent SDK** (Python, MIT), used as a library in-process in the worker.
  The Claude Agent SDK is not allowed.
  - One `Conversation` per stage attempt, with `LocalWorkspace` pointing at `/workspace` (the run's clone). Implement
    does not reuse its conversation across loop iterations; it gets the plan and the latest `feedback-N.md` instead.
  - **Wrapped tools.** V1 uses the SDK's file editor, glob and grep tools with their executor wrapped: the path policy
    (stage allowlist, protected files, no `.git/`, nothing outside the repository after resolving symlinks, no
    writes through symlinks) is checked before every action, and a denial returns an error observation to the
    agent. The confirmation policy was not chosen because headless it only pauses the conversation; SDK hooks are
    subprocess commands. The `git diff` gate re-checks every write afterwards.
  - **No SDK terminal.** Agents run commands through our `run_command` tool: an argv list (no shell), allowed only
    when it starts with one of the pack's prefixes (the build wrapper, read-only `git status|diff|log|show`), with
    output-writing and exec arguments denied, the scrubbed build environment and the build timeout.
  - Nothing is loaded implicitly: user, public and project skills and memory are off, so the target repository's own
    agent files (`AGENTS.md`, `.openhands/`) are ignored and nothing is fetched from the network.
  - The agent is built per profile: only the tools the stage needs. The reviewer's profile is `read_only` (its
    allowlist is empty whatever the stage, no `run_command`) and its only output is the `submit_review` tool, whose
    action is the review schema; the executor checks the criteria ids and writes the review to the state directory,
    outside the repository.
  - LLM configured from settings (model, provider base URL or gateway, key file).
  - Event callbacks stream actions and observations to the control plane (live logs, audit, token accounting).
  - Conversations are not persisted (`persistence_dir=None`): the SDK's event store is not redacted, and each
    attempt starts fresh anyway.
  - `pause()` is used for mailbox `pause` / `cancel`; messages of type `info` are sent into the live conversation
    between agent steps.
  - Never call `conversation.execute_tool()` directly: it bypasses the security analyzer and confirmation policy.
  - Do not use OpenHands' Docker runtime / agent-server or platform features.
- Agent tools beyond the defaults: `ask_human(question, options)` as a custom tool (ends the stage with `needs_input`).
  The agent may use git in its shell (log, diff, stash); checkpoint commits and pushes are made by worker code.
- Skills: per-stage skill directories (Markdown playbooks, e.g. selected Superpowers skills vendored at a pinned commit,
  plus in-house Spring Boot / JUnit / Checkstyle skills). The target repo's own agent config files are ignored.
- A second adapter, LangChain Deep Agents (Python, model-agnostic, LangGraph-native), is planned for a bake-off on
  real tickets: same model, same tickets, compare cost per green PR, steps per stage, gate loops and escalations.

## 5. Gates
- `Gate` interface (synchronous; the worker runs one gate at a time): `run(GateContext) -> GateResult(passed,
  summary, report_refs, feedback_md)`.
- Each gate runs its own command and first deletes its own report files, so a stale report can never make it green.
  Missing reports fail the gate. Reports that are too large (over 20 MB, or over 5,000 files) fail it with
  `report rejected`.
- Coverage gate: diff coverage of the changed lines (added or modified, under the pack's main source roots) against the
  run base, the base-branch commit cloned at setup. Only lines the coverage report lists count; default threshold
  0.90 (`coverage.threshold`).
- A failed gate writes `feedback-<N>.md` as a run artifact (stored by the control plane, never in the repository) and
  sends the run back to Implement. A per-gate retry cap or the global budget (`retry_caps`, §13) ends the run in
  `ESCALATED`.
- Gate logic is generic; the stack pack supplies the commands and report formats (§3.1).
- Java pack: build runs `./gradlew` or `./mvnw` from the repo (never a global install), with `--no-daemon` for Gradle.
  Gate commands are run by worker code, never by the agent. A build runs untrusted code (build scripts, tests,
  plugins); reports are treated as untrusted input.
- Parsers: JUnit XML, Checkstyle XML or SARIF, JaCoCo or Cobertura XML or lcov (diff coverage against the changed
  lines of the verified diff), Sonar issues read from the SonarQube Web API (§5.1). XML is parsed with `defusedxml`,
  with size limits.
- Agent shell commands run with a scrubbed environment.

### 5.1 Sonar gate
Goal: a branch that passes this gate shows no new Sonar issues when the team's CI (e.g. Jenkins) analyses the PR.
CI does not block merges on Sonar, but the platform holds AI-written code to a clean standard.
- **Parity with CI** depends on four things: the same rules (quality profile), a close analyzer version, the same
  analysis settings, and compiled classes. Analysis settings (`sonar.exclusions`, other `sonar.*` properties) live in
  the target repo, so CI and the platform share them. The scan command comes from the stack pack; the Java pack uses
  the repo's own Gradle/Maven Sonar plugin when present (as CI does) and runs after the build, so `.class` files exist.
- **Server:** `sonar.edition` selects the server type. Logic is the same for both; only scan parameters differ.
  - `community` (default, dev Compose): one project per target repo (`sonar.project_key`, default: the repository
    name); runs overwrite each other's analysis.
  - `enterprise` (stubbed in M5): branch analysis with `sonar.branch.name=<run branch>` and `branch=` on the API
    reads, so runs never overwrite `main`.
  - Both use a token (`SDLC_SONAR_TOKEN_FILE`), read at gate time: the local server keeps Force user authentication
    on. It reaches the API as a Bearer header and Gradle as a file path that our init script reads; it is never in
    argv, an environment variable or a log.
- **Java scan (Gradle).** `./gradlew -I <our init script> … test jacocoTestReport sonar`. The init script applies the
  pinned SonarQube plugin only when the repo has none (as CI would use the repo's own) and sets the token from the
  file. Server URL, project key and the JaCoCo report path go as `-Dsonar.*` system properties, which win over the
  repo's declarative settings (`sonar {}` block, `systemProp` in `gradle.properties`). They do not stop the repo's
  build code: it runs in the same Gradle process as the init script and can read the token file or change the
  scanner's properties (V1 has no sandbox, §12.1; post-PoC direction in §16). Maven scans are not supported yet
  (§16). The scanner's working directories in the repo root (`.sonar`, `.scannerwork`) are deleted after the scan.
- **Before the scan:** worker code checks that the server is `UP` and accepts the token (`api/system/status`,
  `api/authentication/validate`); either failing is a stage error, so a down server or a revoked token never loops
  back to Implement. Changed lines that silence Sonar fail the gate without a scan: suppression markers in code and
  any Sonar setting in a build file (Java: `NOSONAR`, `@SuppressWarnings` with `all` / `java:` / `squid:` rules,
  `sonar` text in `build.gradle*` / `pom.xml`; patterns from the stack pack).
- **Gate rule (plain code):** after the scan, worker code waits for the server's background task (task id from
  `report-task.txt`; only `ceTaskId` is read and validated, never a URL from the file; the task must belong to the
  configured project key), reads open issues for the
  analysed branch through `api/issues/search` (up to 10,000), and keeps those located on the run's changed lines (the
  same changed-line set as the coverage gate). File-level issues count when the file was added by the run. All types
  and severities count; resolved issues (accepted, false positive) do not. Any kept issue fails the gate, and the
  issues go to `feedback-N.md`. The server's quality gate status is recorded as information only. A scan that fails
  is a gate failure; a server that cannot answer (unreachable, 401, task failed or timed out) is a stage error.
- **Security hotspots** on changed lines do not fail the gate (reviewing a hotspot is a human decision); they are
  stored as `sonar-hotspots-N.md` for the pre-PR approval. Analysis tokens cannot read hotspots (HTTP 403): the gate
  then logs a warning; a user token of a bot user can.
- Sonar runs one scan at a time per Sonar project (a `flock` on a file keyed on the server URL and project key, held
  from the scan until the issues are read), so results are read before another run overwrites them, even when two
  clones of the same repository share a project key.
- **Coverage parity:** Sonar does not measure coverage; it imports the report the coverage gate already reads
  (Java: JaCoCo XML through `sonar.coverage.jacoco.xmlReportPaths`, path from the stack pack). The coverage gate
  stays (it runs earlier, offline, and gives line-level feedback) and its threshold must be at or above the quality
  gate's coverage-on-new-code condition; the Sonar gate logs a warning when it is not. Sonar counts line and condition
  (branch) coverage; with `coverage.branches: true` the coverage gate uses Sonar's formula, (covered lines + covered
  branches) / (lines + branches) over the changed lines.
- **Quality profile:** the local server uses the team's profile when one can be exported (Quality Profiles → Back up,
  then Restore locally); otherwise the built-in *Sonar way*. Without the team's profile, parity is approximate.

## 6. Human in the loop

| Point | Type | Options |
|---|---|---|
| After plan | Mandatory | approve, edit then approve, request changes, reject |
| After tests (red) | Optional (per repo) | approve, request changes |
| Agent question (`ask_human`) | On demand | answer |
| Retry cap / budget hit | Escalation | hint + retry, fix by hand + resume, abort |
| Before push and PR creation | Mandatory | approve, request changes, abort |

- States: `AWAITING_APPROVAL`, `AWAITING_INPUT`, `ESCALATED`. Waits go through `wait_for_human()`.
- **Request kinds (M6)** — one `approval_request` row per wait; the decision must be one of the options the worker
  offered (the API answers 422 otherwise, 409 when the request is no longer pending):

  | Kind | Run state | Options |
  |---|---|---|
  | `plan` | `AWAITING_APPROVAL` | approve, edit (full plan, validated), request_changes, reject |
  | `tests` | `AWAITING_APPROVAL` | approve, request_changes |
  | `pre_pr` | `AWAITING_APPROVAL` | approve, request_changes, abort |
  | `question` | `AWAITING_INPUT` | answer, abort |
  | `escalation` | `ESCALATED` | retry (with a hint), fix_by_hand (needs a push publisher), abort |
  | `manual_fix` | `ESCALATED` | resume, abort |

  `request_changes` disappears from the options once that kind's rounds reach `retry_caps.change_rounds`. `reject`
  and `abort` end the run `CANCELLED`. Which approvals a run asks for follows the repository's autonomy level, plus
  the tests approval when `optional_gates.approve_tests` is set; `optional_gates.approve_plan: false` removes the plan
  approval at every level. Questions and escalations are always asked.
- **Escalation actions (M6):** retry adds a "Hint from a human" section to the re-entry stage's feedback and resets
  the gate-failure counters and the token count; fix_by_hand pushes the branch (pre-push gate), waits for
  `manual_fix`, then fetches the branch, requires it to descend from the pushed commit, fast-forwards, runs the
  diff gate on the human's changes (everything allowed except protected paths, no symlinks out) and protects the
  changed files from the agents for the rest of the run.
- **Questions (M6):** the planner, test writer and implementer have an `ask_human` tool; the stage stops, the human
  answers, and the stage runs again with the answer in its feedback (at most 3 questions per stage; not a gate
  failure).
- **Change requests** carry a comment plus optional inline comments (file/line or acceptance criterion), written to `feedback.md`.
  Re-entry stage (human picks, default suggested):

  | Change is about | Re-entry |
  |---|---|
  | Code only | Implement |
  | Behaviour / test cases | Tests (and Plan if acceptance criteria change) |
  | Requirement | Plan |

  Everything after the re-entry point is invalidated and re-runs, gates included. Earlier approvals stay valid
  unless their artifacts changed. During a change round the test writer may edit tests; the implementer still cannot.
- Human edits (in the UI or a commit pushed to the run branch) become the new baseline; human-written tests are
  protected. Human commits are fetched by worker code and pass the same diff gates.
- Versioned artifacts (plan v1/v2, PR candidate 1/2); the UI shows the diff between versions.
- Cap on change rounds per gate (default 3).
- Autonomy levels per repo: `supervised` (all gates), `standard` (plan + pre-PR), `autonomous` (escalations only;
  PR review stays human).
- Audit: who, when, what they saw (commit SHA / artifact hashes), decision, comment. In V1 "who" is the single
  local user (name from settings). Later, with login: real identities and optional four-eyes on pre-PR approval.
- Notifications: email or Teams/Slack webhook with a link; pending-approvals inbox; approvals expire after a configured delay.

## 7. Work items, jobs, mailbox
- `work_item` = repo + branch + PR. It holds 1..n `job`s (`initial | follow_up | change_request`), each with an entry stage.
- **One active job per work item** (one writer per branch); others are queued.
- Jobs update the same branch and PR; the PR description gets a section per job.
- V1: a finished worker may stay idle for a short time (e.g. 30 min) to take the next job on the same branch.
  A worker is never reused for another work item.
- **Mailbox** per work item: messages `info | instruction | pause | resume | cancel`.
  - Delivered between stages always; `info` also between agent turns (hook after tool calls). Never mid tool call.
  - `instruction` is handled as a change request.
  - Status: `pending → delivered → applied | rejected`, shown in the UI and audited.
- As built (M9):
  - **Follow-up job** (`POST /api/work-items/{id}/jobs`, entry stage `plan`, `tests` or `implement`; one queued job
    per work item). The worker clones the base branch, fetches the pushed run branch and resets to it. The run base
    is the merge base with the base branch and the last push is the branch tip: the PR diff and the review cover the
    whole branch, the pre-push gate checks what this job adds (from the tip it started from, so earlier jobs' and
    human commits pass), and the next push is a fast-forward. No rebase when the base branch moved. A missing run
    branch fails the job at setup. The follow-up's agent prompts get an `# Earlier jobs on this branch` section:
    each earlier `DONE` job's request, PR text and latest review findings (at most 20,000 characters, oldest cut
    first), so a request like "do the review suggestion" can be acted on.
  - **PR per job:** the control plane stores each job's PR title and text (`job.pr_title`, `job.pr_section`). The
    PR keeps the first job's title. With two jobs or more the body is `# Job <n> (<kind>)` sections joined by `---`,
    capped at 60,000 characters (the oldest sections are cut first). One job: the body as the worker wrote it. A
    `DONE` job from before M9 has no stored section: it gets its latest `pr.md` artifact's text.
  - **Mailbox at stage boundaries:** before every stage, and once more after the pre-PR approval and before the
    push, the worker delivers every pending message, oldest first:
    - `info` becomes a `## Notes from humans` feedback section for the next agent stage (Plan, Tests, Implement,
      and Review when an agent runs it) and is settled applied when shown;
    - `instruction` re-enters Implement once it has passed (else the next stage), with a `## Instruction from a
      human` section;
    - `pause` moves the run to `PAUSED`; the worker keeps heartbeating and reading every type until `resume` or
      `cancel` (notes and instructions sent meanwhile are taken in before the next stage);
    - `resume` without a pause and a `pause` while paused are rejected;
    - `cancel` settles the rest of its batch rejected, resets to the checkpoint and ends the run `CANCELLED`.
    - `pause`, `resume` and `cancel` are refused (409) when no run of the work item is active or queued.
    - The run page's Cancel on a `PAUSED` run posts a `cancel` message (`POST /api/runs/{id}/cancel` does not take
      paused runs: the paused worker ends the run itself).

    Notes no agent stage saw are rejected before the run ends. Whatever way a run ends (worker, sweep, crash, API),
    the control plane rejects the messages it still holds and the work item's pending `pause`/`resume`/`cancel`. Applied `info` and `instruction` texts are listed in
    the job's PR section under `## Notes from humans` (one line each).
  - **Between agent turns:** agent stages get an inbox. After a tool observation (at most every 2 s) the OpenHands
    runner reads `info` messages, pauses the conversation (the pause lands between steps, never mid tool call) and
    sends each as a `## Note from a human` user message, then runs again. Each is settled applied once it is in the
    conversation; a note the runner read but never sent (the run broke first) goes to the next agent stage's
    `## Notes from humans` section.
  - **Idle reuse** was removed with the control plane / worker split (2026-12-01): every run gets its own worker.

## 8. Data model (control plane only)
- `repository` (url, build_tool, config, autonomy_level)
- `work_item` (repository_id, base_branch, branch, pr_id, pr_url, status) — `base_branch`: the branch the run starts from
- `job` (work_item_id, kind, request_text, entry_stage, status, budgets)
- `run` (job_id, status, current_stage, worker_token_hash, heartbeat_at) — one execution of a job
- `stage_result` (run_id, stage, attempt, status, checkpoint_sha, summary, started_at, ended_at)
- `gate_result` (stage_result_id, gate, passed, summary, report_ref)
- `artifact` (run_id, name, version, storage_ref, sha256)
- `approval_request` (id, run_id, stage, kind, status `pending|decided|expired|cancelled`, payload JSON (summary,
  options, artifacts as name+version, checkpoint_sha, suggested_reentry, question, choices), requested_at,
  expires_at, decided_by, decided_at, decision, comment, reentry_stage, decision_data JSON (inline comments, edited
  plan, answer)) — the decision's audit event records the artifacts' sha256 and the checkpoint SHA
- `artifact` versions: `max(version) + 1` per name; v1 at `<artifact_dir>/<run>/<name>`, vN at `<run>/v<N>/<name>`
- `message` (work_item_id, run_id (set at delivery), type, body ≤ 20,000 characters, sender, status
  `pending|delivered|applied|rejected`, note, created_at, delivered_at, settled_at)
- `job.pr_title`, `job.pr_section`: the job's PR title and text; the control plane composes the PR from them
- `log_line` (id, run_id, stage, level, text ≤ 4000 characters, ts) — written by `ControlPlaneClient.log`; object
  storage later
- `audit_event` (actor, action, target, payload, ts)

## 9. Internal API (worker → control plane)
Authenticated by a short-lived run-scoped token, read from a secret file. Every path is under `/internal/v1/` and
every call sends `X-SDLC-Contract: 1`; the table lists the purpose of each call (the M8 list below has the paths
as built).

| Call | Purpose |
|---|---|
| `GET /internal/v1/runs/{id}/job` | Job, repo, branch, entry stage, config, request text |
| `POST /internal/v1/runs/{id}/stages/{stage}` | Stage start / result, gate results, checkpoint SHA |
| `POST /internal/v1/runs/{id}/logs` | Batched log lines (fanned out to UI via SSE) |
| `PUT /internal/v1/runs/{id}/artifacts/{name}` | Reports, diffs, plan, feedback files |
| `POST /internal/v1/runs/{id}/approvals` | Create approval request or question |
| `GET /internal/v1/runs/{id}/inbox?wait=30` | Long-poll: decisions, messages, pause/cancel |
| `POST /internal/v1/runs/{id}/heartbeat` | Liveness |
| `POST /internal/v1/runs/{id}/finish` | Run outcome (`DONE` or `FAILED`, with error) |
| `POST /internal/v1/runs/{id}/pr` | Control plane creates or updates the PR (after the worker has pushed) |

- Worker code pushes the run branch directly to the Git host with the repo-scoped write token (§12.2).
- Worker code runs the Sonar scan and reads issues from the SonarQube Web API (§5.1), with a token read from a file.
- `ControlPlaneClient` has one implementation, over HTTP: `/internal/v1/runs/{id}/...` with the run token and the `X-SDLC-Contract: 1` header (another major: `426`). `packages/contract/openapi.json` and `schemas/*.json` are the checked-in contract.
- M8 internal API as built (under `/internal/v1/` since A): `/internal/v1/runs/{id}/` + `job`, `stages/{stage}/start`, `stages/{stage}/finish`, `logs`
  (≤ 500 lines), `heartbeat`, `artifacts/{name}` (PUT, ≤ 16 MB), `finish`, `human-requests` (POST) and
  `human-requests/{rid}?wait=` (≤ 30 s), `pr`. Bearer run token (sha256 in `run.worker_token_hash`, issued at
  launch); 401 without a valid token, 409 once the run has ended, 426 for a missing or other contract major. The
  routes delegate to `WorkerApi` (the control plane's side of the contract).
- M6 client calls: `request_human(run_id, request) -> id` (the approvals POST), `human_reply(run_id, id, wait_s)`
  (the inbox long-poll; `WorkerApi` polls the database every 0.5 s) and `open_pr(run_id, title, body) -> url`
  (the PR call; no PR, and the API token is never sent, for a repository outside `SDLC_GIT_BASE_URL` or while
  no API token file is set: the branch is still pushed).
- M9 internal calls: `messages(run_id, types, wait_s)` (`GET messages?types=info,pause&wait=`, ≤ 30 s long poll;
  delivers), `settle_message(run_id, id, applied, note)` (`POST messages/{mid}`), `set_paused(run_id, paused)`
  (`POST pause`), `next_run(run_id, wait_s) -> id` (`POST next`: only the token of a run that ended `DONE` within
  `SDLC_WORKER_IDLE_S`, 409 when idle reuse is off; the token then moves to the claimed run), and `finish_run` with
  `CANCELLED`.
- M9 public API: `GET /api/work-items/{id}` (branch, PR, jobs with run ids), `POST /api/work-items/{id}/jobs`
  (`{request_text, entry_stage}`; 409 while a job is queued), `GET` and `POST /api/work-items/{id}/messages`
  (`{type, body}`; a body is required for `info` and `instruction`); `RunOut.job_kind`.
- Public API (no login in V1): `GET /api/approvals?status=&run_id=`, `GET /api/approvals/{id}`,
  `POST /api/approvals/{id}/decision`, `GET /api/runs/{id}/artifacts`, `GET /api/runs/{id}/artifacts/{name}?version=`
  (plain text with `nosniff`, read only from inside the artifact directory).
- M7 public API: `GET /api/runs/{id}/logs?after=&limit=`, `GET /api/runs/{id}/events` (SSE: `log` events with
  the line id as `id:`, `run` events on state changes, keep-alive comments; honours `Last-Event-ID`; ends when the
  run has ended or is parked, or after 30 s with `retry: 1000` so the browser reconnects: uvicorn waits for open
  connections before it shuts down or reloads), `POST /api/runs/{id}/cancel` (queued, waiting or parked runs only),
  `GET /api/repositories`, `GET /api/repositories/{id}`, `PATCH /api/repositories/{id}` (config validated).

## 10. Run state machine
`QUEUED → RUNNING(stage) → [AWAITING_APPROVAL | AWAITING_INPUT] → RUNNING → … → PR_OPEN → DONE`
Side states: `ESCALATED`, `PAUSED`, `PARKED` (approval timeout), `FAILED`, `CANCELLED`, `INTERRUPTED`
(control plane restart or lost heartbeat). Since M6 an `ESCALATED` run has a live worker waiting for the human, so
the sweeps treat it like the other waiting states; `ESCALATED → PARKED` when its request expires.

## 11. Workspace, checkpoints, pauses
- V1: one repository per run in `/workspace`. Worker code (never the agent) runs git for checkpoints and pushes,
  always with `-c core.hooksPath=/dev/null`.
- **Start:** worker code clones the target branch and creates the run branch `agent/wi-<work_item_id>` (one per work item, shared by its jobs and its PR, §7).
- **After each stage:** worker code makes a local checkpoint commit and records its SHA via the API.
  The path allowlist / protected-files gate runs on `git diff <last checkpoint>..HEAD`. If the agent rewrote history
  (the last checkpoint is no longer an ancestor of `HEAD`), the stage fails and restarts from the checkpoint.
- **Pushes (M6):** worker code pushes `agent/wi-<n>` only after the pre-PR approval (or at once in `autonomous`
  mode) and when the human picks fix_by_hand. Each push squashes the commits since the last push (or the run base)
  into one, so the remote history only grows and no push needs `--force`. The pre-push gate checks everything since
  the run base. A change request never resets the workspace behind the last pushed commit.
- Mid-stage crash: `git reset --hard <checkpoint> && git clean -fdx`, restart the stage.
- Build caches: one Gradle/Maven (or pip/npm) cache volume **per repository**.
  A cache shared across repositories would let one run poison another's builds.
- `/state` (outside the repository) holds conversation persistence and run-local state; it is never committed.
- **V1: pause and wait.** The worker container stays alive during human waits (long-poll on the inbox),
  max wait 24–48 h then `PARKED`. Lost heartbeat → `INTERRUPTED` (§10), user restarts the run.
- **V2 (Kubernetes): checkpoint and resume.** `wait_for_human` raises `Suspend`, worker exits; on decision a new Job
  starts, reattaches to the run PVC or re-clones the run branch, verifies `HEAD == checkpoint_sha`, continues.
  Agent sessions restart fresh with the summary and `feedback.md`.
- After the PoC, with the sandbox (§12.4), the working repository moves to the sandbox and worker code keeps a trusted
  repository fed by verified git bundles.

## 12. Security

### 12.1 V1 (proof of concept): no sandbox
- The agent and its tools run in the worker process, as the same user, inside the worker container. **The agent can
  read anything the worker can, including the LLM key, the Git write token and the Sonar token.** So can the repo's
  build code, which the gates run (e.g. a `build.gradle` the implementer edited reading the Sonar token file).
- Accepted for the PoC only because:
  - V1 runs only on the sample repository and on non-sensitive repositories;
  - Gitea branch protection on `main` / `master` and release branches, with the platform's bot user not allowed
    to push there: the Git token cannot push to them;
  - the LLM key is dedicated to the platform, with a spending limit, and is rotated after the PoC;
  - container hardening and the egress allowlist limit where data can go (§12.3).
- The sandbox (§12.4) is required before the platform is used on sensitive repositories.
- Prompt injection through issue text or repository content is bounded by the egress allowlist, the diff gates,
  human approvals and the review stage, not by isolation.

### 12.2 Git and secrets (V1)
- Secrets (LLM key, Sonar token, Git write token, run token) are mounted as files, not environment variables, so they do not
  appear in process listings, crash dumps or logs. In V1 this does not hide them from the agent.
- Never log secrets, never write them into git config, never put them in prompts.
- **Push:** worker code pushes the squashed run branch with a repo-scoped token supplied through `GIT_ASKPASS` at push
  time only. The control plane creates the PR with its own API token.
- **Pre-push gate:** path allowlist and protected files; no changes to CI files, `.gitattributes`, `.gitmodules`;
  no symlinks pointing outside the repository; secret scan (patterns + exact secret values). The exact values are
  the contents of every configured secret file: `SDLC_LLM_API_KEY_FILE`, `SDLC_SONAR_TOKEN_FILE`,
  `SDLC_GIT_TOKEN_FILE` and `SDLC_GIT_API_TOKEN_FILE` (missing files are skipped). `.sdlc/plan.json` is pushed on
  purpose. Findings name the pattern or the secret's index, never its value.
- Git tokens are files too: `SDLC_GIT_TOKEN_FILE` (the bot's push token, also used to clone and fetch private
  repositories) and `SDLC_GIT_API_TOKEN_FILE` (control plane, PR creation). `dev/gitea_setup.py` creates both.
- Log batches are also scanned for exact secret values before they leave the worker.

### 12.3 Container hardening
- Non-root user, `--cpus/--memory` limits, PID limit, read-only root FS with writable `/workspace`, `/state`, `/tmp`
  and cache volumes, `--cap-drop=ALL`, `no-new-privileges`, dedicated network. Never mount the Docker socket.
- One worker image per stack pack, all built on a shared base layer.
- V1 dev (M8): workers run with `--network host`, so they reach the control plane, Gitea and Sonar on the host's
  loopback without URL rewriting. A dedicated network, the egress allowlist and gVisor are deferred (user decision);
  until then the worker can reach anything the host user can.
- Egress allowlist (LLM gateway, Git host, local Sonar, the stack's package registry, control plane), enforced outside
  the container (host firewall or egress proxy; NetworkPolicy on Kubernetes).
- Optional: run the container with gVisor (`--runtime=runsc`) when the host allows it; no code change. Measure the
  build slowdown first.
- Agent shell commands run with a scrubbed environment. Agent actions are logged with the run ID.

### 12.4 Sandbox (after the PoC)
Design kept for the next version; not built in V1.
- **Step 1, one container, two users:** `runner` (trusted: agent loop, LLM calls, allowlist decisions, trusted repo,
  push, report parsing, secrets) and `sandbox` (untrusted: exec service on a Unix socket for shell commands, all file
  I/O under `/workspace`, builds, gate commands, git commits). Linux keeps another UID's `/proc/<pid>/environ`,
  memory and 0400 files out of reach, so the sandbox cannot read the runner's secrets.
- **The runner never opens a path under `/workspace` or a path chosen by the LLM**, and never runs git in the
  sandbox's repository. Path checks alone fail: the LLM can ask for `/run/secrets/...` or `/proc/self/environ`, and
  the sandbox can swap a file for a symlink between check and read. Only data crosses (output, file bytes, reports,
  bundles), treated as untrusted.
- **Sandbox commits, runner pushes.** The sandbox creates a git bundle per checkpoint; the runner fetches it into a
  trusted bare repository (`/state/repo.git`) and verifies: parent is the last checkpoint, path allowlist and
  protected files, no symlinks outside the repo, no CI / `.gitattributes` / `.gitmodules` changes, secret scan.
  The runner never runs git in the sandbox's repo because its config can execute commands (`core.fsmonitor`,
  `core.sshCommand`, filter drivers) or redirect a push (`url.<x>.insteadOf`).
- OpenHands terminal and file tools are replaced by tools that forward to the exec service (custom tools vs. custom
  workspace: to be decided).
- Optional iptables `--uid-owner sandbox` rule to limit the sandbox user to the package registry and local Sonar.
- **Step 2, separate container:** the exec service moves to its own container with its own network and gVisor; the
  socket becomes authenticated HTTP. On Kubernetes, two pods (containers in one pod share a network namespace).
- Later: the LLM key held by a gateway or proxy instead of the worker.

### 12.5 Control plane
- V1: no login (single user in a dev VM). The control plane listens only on localhost or the VM's private network,
  because anyone who can reach it can start runs and approve them.
- The internal worker API (§9) is always authenticated with run-scoped tokens, login or not.
- Later: OIDC login (any provider, e.g. Keycloak); only authenticated users approve.
- Source code is sent to the LLM provider: check the provider's data terms before using a repository.

## 13. Per-repository config (`.sdlc/config.yaml` or stored in the control plane)
```yaml
stack: java                 # java (V1) | python | angular
build_tool: gradle          # java pack: gradle | maven
java_version: 21            # java pack
formatter: none             # none | spotless (java pack)
coverage: { mode: diff, threshold: 0.90, branches: false }   # branches: count conditions as Sonar does
autonomy: supervised        # supervised | standard | autonomous
retry_caps: { plan: 3, tests: 3, build: 3, style: 3, coverage: 3, review: 3, sonar: 3, global: 6 }
budgets: { max_tokens: 2000000, max_minutes: 120 }   # max_tokens enforced (ESCALATED); max_minutes later
sonar: { project_key: my-service }   # default: the repository name; server URL, edition and token file are platform
                                     # settings (SDLC_SONAR_URL, SDLC_SONAR_EDITION, SDLC_SONAR_TOKEN_FILE)
optional_gates: { approve_tests: false, approve_plan: true, mutation_testing: false, triage: false }
```

## 14. Kubernetes readiness (design rules now, implementation later)
- Postgres for state, DB-backed queue, stage-level persistence, structured logs to stdout, health endpoints,
  SIGTERM handling (mark runs `INTERRUPTED`), config via env vars and mounted files, artifacts behind a storage interface.
- Same worker image on Docker and Kubernetes. Control plane ServiceAccount only needs to create/watch Jobs.
- Testcontainers needs a container runtime. Never mount the Docker socket into the worker; options are a dedicated
  remote Docker host per run, or no Testcontainers in V1. Decide per project.

## 15. Future (not V1)
- More Git hosts as `ScmClient` adapters: Bitbucket, GitHub, GitLab.
- Login (OIDC) and multiple users, with roles and optional four-eyes approvals.
- Optional BDD per repository: Gherkin scenarios written in the plan stage (dry-run gate, part of the plan
  approval), run by the stack's BDD tool (Cucumber-JVM, pytest-bdd / behave, Cucumber.js / playwright-bdd).
- Stack packs for Python and Angular repositories (§3.1), each with its own worker image, tools and agent skills.
- Specialised workers on existing code, separate from feature runs: raise test coverage, fix Sonar issues, and similar
  maintenance tasks. Same pipeline, gates and sandbox; different entry stage and agent profiles.
- Runner/sandbox isolation (§12.4), then a separate sandbox container; LLM key held by a gateway.
- Full SDLC on the same work item: idea → requirements → design → build → integrate → release → deploy → operate.
- Role agents as profiles: BA, architect, QA, developer, reviewer, security, release manager, DevOps, SRE.
  Collaboration through artifacts and bounded `consult(role, question)`; producer and checker always differ;
  each role escalates to its human counterpart. No free-form agent chat.
- Shared knowledge base searchable by all roles (`kb_search`).
- Deploy phase calls a CD system (e.g. Jenkins) via API; production always human-approved.
- Traceability chain: idea → story → scenario → test → commit → PR → build → release → deployment.

## 16. Open questions
- Sonar parity: can the team's quality profile be exported? Which SonarQube version does CI use (pin the local
  analyzer close to it)?
- Sonar scan without repo build code holding the token (post-PoC, with the sandbox): e.g. build in the sandbox, then
  run the standalone scanner from worker code on the compiled classes with `-Dproject.settings=<our file>`.
- Sonar for Maven repositories: how the token reaches the Maven scanner without an environment variable, a
  command-line argument or a second copy of the secret (Gradle is solved by an init script that reads the file).
- Later: automated "dependency declarations only" check for Gradle (Groovy / Kotlin DSL), Maven, Python, npm.
- After the PoC: how replacing terminal/file tools fits the OpenHands SDK (custom tools vs. custom workspace).
- LLM provider and model for the PoC.
- Testcontainers usage in target projects.
- Docker or rootless Podman; gVisor available?

## 17. Decision log
- Orchestrator is deterministic code; LLMs propose JSON only.
- One agent session per stage; fresh reviewer.
- Control plane owns the DB; worker uses the internal API only.
- V1 worker runs in Docker, pause-and-wait; V2 Kubernetes, checkpoint-and-resume.
- Python/FastAPI control plane; OpenHands SDK as the agent engine behind `AgentRunner` (Claude Agent SDK not allowed).
- Deep Agents is the planned second engine for a bake-off; the primary may change based on its results.
- Angular UI instead of React.
- Own state machine on Postgres (LangGraph optional, not required).
- 2026-11-30 (M2): run branch `agent/wi-<work_item_id>`, one per work item. Generic always-protected files (`.gitmodules`,
  `.gitattributes`, CI files, `.sdlc/config.yaml`) live in core; stack packs add their own. Worker git ignores global and
  system config and disables hooks and fsmonitor. The pipeline does not push until the pre-PR approval exists (M6).
- 2026-11-30 (M1): transition table in `app/core/states.py` (`RUNNING → DONE` allowed for runs without a PR); a lost
  heartbeat and a control plane restart both mark active runs `INTERRUPTED`; a restart of a run is a new run of the
  same job; the worker ends a run with an explicit `finish` call.
- 2026-11-30: V1 worker holds the LLM key (simpler); a gateway-held key is a later option.
- 2026-11-30: The worker pushes with a repo-scoped, expiring Git write token; the control plane only creates PRs.
- 2026-11-30: The implementer may change dependency declarations; resolution only through the configured package registry;
  V1 relies on human review of build-file diffs at the pre-PR approval (no automated check).
- 2026-11-30: Coverage gate uses diff coverage on changed lines (default 90%).
- 2026-11-30: Sonar gate fails on any open issue on the run's changed lines, all types and severities, so CI shows no
  new issues on the PR; quality gate status is information only; hotspots go to the pre-PR approval. Server edition is
  switchable: Community locally (one project per repo, no token), Enterprise later (branch analysis, token as a file).
  Supersedes "quality gate passed".
- 2026-11-30: Coverage gate stays alongside Sonar; the Sonar scan imports the same JaCoCo report and the gate's
  threshold stays at or above Sonar's new-code coverage condition; optional branch coverage in M5.
- 2026-11-30: Stage 5 is Checkstyle check-only; an optional formatter runs as the last step of Implement.
- 2026-11-30: Stubs are policed by the red gate (every new test must fail with an assertion error or
  `UnsupportedOperationException`), not by a "signatures only" code check.
- 2026-11-30: V1 is a proof of concept without a sandbox: the agent can read the worker's secrets. Accepted only on
  the sample and non-sensitive repositories, with a dedicated spend-limited LLM key and branch protection on
  `master` and release branches.
- 2026-11-30: Sandbox designed for after the PoC (§12.4): first two users in one container (`runner` / `sandbox`,
  sandbox commits, runner fetches verified bundles and pushes), then a separate container.
- 2026-11-30: Build caches are per repository, not shared across repositories.
- 2026-11-30: V1 runs in a dev VM with Docker, single user, no login; control plane not exposed beyond the VM.
- 2026-11-30: Git host is Gitea (self-hosted; Docker Compose in dev) instead of Bitbucket; Bitbucket and GitHub
  become later `ScmClient` adapters. Git writes use a dedicated bot user with write access to target repos only.
- 2026-11-30: No BDD in V1; the plan carries acceptance criteria. BDD becomes an optional per-repository feature later.
- 2026-11-30: The platform is stack-agnostic; stack-specific tools, paths, parsers, images and agent profiles live in
  stack packs. V1 ships the Java / Spring Boot pack; Python and Angular packs come later.
- 2026-11-30 (M3): the `Gate` interface is synchronous (the worker runs one gate at a time). Each gate runs its own
  command (Gradle: `test`; `checkstyleMain checkstyleTest`; `test jacocoTestReport`) and deletes its own reports
  first. Diff coverage is measured against the run base. Feedback is a run artifact outside the repository. Defaults:
  retry caps 3 per gate, global budget 6; reaching either ends the run in `ESCALATED`. Report XML may declare a
  DOCTYPE (JaCoCo does); entity declarations and external references stay forbidden.
- 2026-11-30 (M4): `AgentRunner` is synchronous. Agent actions are checked by wrapped tool executors (path policy
  on the SDK file editor, glob and grep), not by the security analyzer or confirmation policy; verified by a test
  that a forbidden write is denied in a real conversation. No SDK terminal: an allowlisted, shell-free
  `run_command` tool with the scrubbed build environment. Implicit skills, memory and repository agent files are off.
- 2026-11-30 (M4): one conversation per stage attempt; Implement gets the plan and the latest feedback instead of a
  resumed conversation. The plan is `.sdlc/plan.json` validated by a schema gate that retries Plan.
- 2026-11-30 (M4): the red gate compares test outcomes with a baseline run on the checkpoint before the test
  writer; a failing red gate retries Tests. Stage handlers may return a check verdict (`StageOutcome`); retry
  targets: Plan to Plan, Tests to Tests, gates to Implement.
- 2026-11-30 (M4): tokens and cost are stored per stage result; the run escalates when its tokens exceed
  `budgets.max_tokens`. Agent stages run only when `SDLC_LLM_MODEL` is set; the key is read from
  `SDLC_LLM_API_KEY_FILE` at each stage start and redacted from agent events.
- 2026-11-30 (M4 review): glob and grep paths are anchored at the repository root and absolute, home or `..`
  patterns are denied (the SDK resolves relative paths against the process cwd); ripgrep is required. Conversations
  are not persisted (unredacted event store). `app/agents` sets `LITELLM_MODE=PRODUCTION` before the SDK loads, so
  LiteLLM never copies `.env` into the environment, and `LITELLM_LOCAL_MODEL_COST_MAP` (no price-list fetch).
- 2026-11-30 (M3 review): the worker heartbeats from a background thread every 30 s while a stage runs, so a long
  gate command is not mistaken for a dead worker. `ESCALATED` runs (worker ended, waiting for a human) are left alone
  by the startup and stale-heartbeat sweeps and keep their escalation reason.
- 2026-11-30 (M5): Review is an agent stage handler (handlers win over the gate runner). The reviewer is read-only
  and answers only through a `submit_review` tool whose action is the review schema; the executor requires exactly
  the plan's acceptance-criteria ids. Code fails Review on any blocking finding or criterion not met; suggestions are
  information. One fresh retry when no review is submitted, then the stage fails.
- 2026-11-30 (M5): the Sonar server needs a token on Community too (Force user authentication stays on), read from
  `SDLC_SONAR_TOKEN_FILE` at gate time; supersedes "Sonar scan needs no token". Gradle gets it through our init script
  (file path, not value); server URL, project key and report path are `-D` properties, which beat the repo's
  declarative settings (not its build code, §12.1). Maven scans are deferred. Only `ceTaskId` is read from `report-task.txt`. Server failures are stage errors;
  scan failures and issues on changed lines are gate failures. Hotspots are an artifact, never a failure.
- 2026-11-30 (M5): optional branch coverage (`coverage.branches`) with Sonar's formula; a coverage threshold below
  Sonar's `new_coverage` condition is a warning. Failure triage is opt-in and applies to build-gate failures only:
  `impl_bug` loops, anything else escalates.
- 2026-11-30 (M5 review): Sonar preflight (server `UP`, token valid) before the scan, so server and token problems are
  stage errors; new suppressions and build-file Sonar settings on changed lines fail the Sonar gate (patterns from the
  stack pack); the CE task must belong to the configured project; the Sonar lock is keyed on server URL + project key.
  `.sdlc/plan.json` is protected after the Plan stage (core rule), and Review fails when there is no valid plan.
- 2026-12-01 (M6): one request mechanism for every human wait: an `approval_request` row plus `wait_for_human()`.
  Six kinds (plan, tests, pre_pr, question, escalation, manual_fix), each with the options the worker offers; the
  control plane and the worker both check a decision against them. Autonomy levels pick the approvals.
- 2026-12-01 (M6): requests expire after `SDLC_APPROVAL_EXPIRY_H` (default 24) and the run is `PARKED`. `ESCALATED`
  now has a live waiting worker, so the recovery sweeps interrupt it when its worker is gone; supersedes the M3
  review decision that left `ESCALATED` runs alone.
- 2026-12-01 (M6): worker code pushes only after the pre-PR approval (or in `autonomous` mode) and on fix_by_hand;
  each push squashes since the last push, so no push needs `--force`; resets never go behind the last push. The
  pre-push gate scans for every configured secret file's value. `.sdlc/plan.json` is part of the PR.
- 2026-12-01 (M6): the PR text is a code template (request, acceptance criteria, gate summaries, review summary,
  build files, hotspot artifacts); the PR-writer agent of §3 is deferred. The PR stage is pipeline code: render,
  approve, push, `open_pr`, DONE.
- 2026-12-01 (M6): escalation actions: retry with a human hint (counters and tokens reset), fix by hand on the
  pushed branch (fetched, must descend from the push, diff-gated, the changed files then protected from agents),
  abort. Triage suggests the re-entry stage (`test_bug` tests, `spec_ambiguity` plan, `env_issue` build).
- 2026-12-01 (M6): agents ask through an `ask_human` tool (planner, test writer, implementer); the stage re-runs with
  the answer in its feedback, at most 3 questions per stage; without a human loop a question fails the stage.
- 2026-12-01 (M7): run logs are stored (`log_line`) and streamed to the UI as Server-Sent Events, polled from the
  database every 0.5 s with a fresh session per poll; a reconnect resumes after `Last-Event-ID`.
- 2026-12-01 (M7): for the tests and pre-PR approvals the worker stores `changes.json` with both full texts of every
  changed file (binary, non-UTF-8 and oversized files carry none; caps 200,000 characters per file and 2,000,000 per
  artifact), so the Monaco diff and inline comments use real file line numbers. Dependency files are flagged.
- 2026-12-01 (M7): the control plane serves the built UI from `SDLC_WEB_DIR` (default `web/dist/web/browser`)
  after every API route; unknown non-API paths without an extension get `index.html`.
- 2026-12-01 (M7): Monaco is loaded with `ngx-monaco-editor-v2` from the app's assets (`min/vs`), not bundled; the
  user approved the extra package. Gate details stay in stage summaries and feedback artifacts (no new
  `gate_result` writes).
- 2026-12-01 (M8): workers in containers talk to the control plane only over the internal API with a run-scoped
  token issued at launch (only its sha256 is stored). The routes delegate to the in-process client, so both
  launchers share one implementation (since A: `WorkerApi`, and every worker uses HTTP). The HTTP client batches log lines, redacts exact secret values (log text, run
  errors) and retries only connection errors.
- 2026-12-01 (M8): `DockerLauncher` uses the Docker CLI, not an SDK. Containers run as the host user, read-only, with
  all capabilities dropped and limits. Secrets are read-only file mounts under `/run/secrets/`; the Git API token is
  never mounted. Build caches are host directories per repository (a fresh named volume would be root-owned).
- 2026-12-01 (M8): V1 dev workers use `--network host`; the egress allowlist, a dedicated network and gVisor are
  deferred (user decision). One multi-stage `Dockerfile` (`base`, `worker-java`, `control-plane`); the stack pack
  names its image (`agentic-sdlc-worker-java`).
- 2026-12-01 (M9): a follow-up job starts from the pushed run branch, with the merge base as its run base; no
  rebase in V1. The PR keeps the first job's title and gets a section per job. Only one job of a work item may be
  queued at a time.
- 2026-12-01 (M9): mailbox messages are delivered at stage boundaries (and after the pre-PR approval, before the
  push); `info` also reaches a running agent between turns through `conversation.pause()` and `send_message`. The
  worker settles what it holds before it ends the run; the control plane rejects whatever is left when a run ends. Messages are untrusted text: they go
  into marked feedback sections or user messages, never into the system message.
- 2026-12-01: `optional_gates.approve_plan` (default true) lets a repository skip the plan approval at any autonomy
  level; tests and pre-PR approvals follow the level as before.
- 2026-12-01: follow-up prompts carry earlier jobs (request, PR text, review findings); Implement may edit
  `README.md` and `docs/**`; the Plan prompt lists the paths Tests and Implement may change.
- 2026-12-02 (UI licence): the UI pins the last MIT releases of the Prime packages: `primeng` 21.1.10,
  `@primeuix/themes` 2.0.3 and `primeicons` 7.0.0. From `primeng` 22, `@primeuix/*` 3 / 1.x and `primeicons` 8 they
  ship under the PrimeUI licence (free only below size limits, otherwise commercial). `primeng` 21 declares Angular 21
  peers; `web/package.json` overrides them to the app's Angular 22. Build, unit and Playwright tests pass on this pair.
  Do not upgrade these packages past those versions without a licence review.
- 2026-12-01 (UI): the web UI has a top bar (Overview, Runs, Approvals, Repositories, New run) and opens on an
  Overview page (what needs you, active runs with a pipeline strip, recently finished, repositories). The run page
  shows a nine-stage stepper, an approval banner and a filterable live log; the approval page keeps the decision form
  in a sticky side panel; New run uses repository cards and shows which stages will ask for approval (mirroring
  `required_approvals`). System fonts and no new packages. Spec: docs/superpowers/specs/2026-12-01-web-ui-redesign-design.md.
- 2026-12-01 (A): the code is a uv workspace of `contract`, `control-plane`, `worker-core` and `worker-java`; the
  control plane and the workers share only the contract. In-process workers and idle reuse are gone; the launcher is
  chosen per run (`local` subprocess or `docker`). Agent prompts are files (`prompts/common/<step>/`, the stack's
  `prompts/<step>/`), hashed in each run's log. Spec: docs/superpowers/specs/2026-12-01-control-plane-worker-split-design.md.
- 2026-12-01 (M9): idle worker reuse (`SDLC_WORKER_IDLE_S`, off by default) is for in-process workers only; a worker
  container runs one run, because it mounts only that run's directory. (Removed in A.)
