# M5 — Review and Sonar Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A full run on the sample repository reaches "ready for PR" (`DONE`) with two more stages green:
- **Review:** a fresh, read-only reviewer agent returns validated JSON findings. Blocking findings route back to
  Implement.
- **Sonar:** a scan on the local SonarQube server. The gate fails on any open issue on the run's changed lines.

**Architecture:**
- **Review stage.** The REVIEW stage becomes an agent stage handler, like Plan, Tests and Implement in M4.
  - The reviewer is read-only: no write paths and no `run_command`. Worker code embeds the diff in the prompt.
  - It returns its verdict through a `submit_review` tool. The tool's action schema is the review JSON, so the SDK
    validates it. Our executor also checks that the acceptance-criteria ids match the plan, then writes the review
    to the state directory.
  - A plain-code verdict fails the stage on any blocking finding or any acceptance criterion marked not met. The
    pipeline then retries Implement with `feedback-N.md`, under the `review` retry cap.
- **Sonar stage.** A gate run by worker code:
  - The stack pack supplies the scan command. For the Java pack this is Gradle with our init script, which adds the
    Sonar plugin when the repo has none and reads the token from a file.
  - The scan imports the coverage gate's JaCoCo XML.
  - Worker code waits for the server's background task, then reads open issues through the Web API.
  - It keeps the issues located on the run's changed lines, the same set the coverage gate uses.
  - One scan runs at a time per repository (a file lock).
- **Coverage parity.** The coverage gate can optionally count branches, using Sonar's formula, so its verdict matches
  Sonar's.
- **Failure triage.** An optional LLM call classifies build-gate failures. Only `impl_bug` loops back to Implement;
  any other category escalates.

**Tech Stack:**
- Python 3.12. httpx is already a dependency, so this plan adds no new Python dependency.
- SonarQube Community `26.11` (dev Compose, `127.0.0.1:9000`).
- SonarQube Gradle plugin `org.sonarsource.scanner.gradle:sonarqube-gradle-plugin:7.6.0.18749`, pinned in our init
  script. It is resolved by Gradle from the Gradle Plugin Portal and Maven Central; it is not a Python dependency.
- OpenHands SDK `1.65.0` (M4).

**Spec:** `docs/roadmap.md` (M5), `docs/architecture.md` §3, §3.1, §4, §5, §5.1, §12.2, §13, §16, §17, `CLAUDE.md`.

## Global Constraints

- **Worker side stays DB-free.** New modules live in `app/agents/`, `app/gates/` and `app/stacks/`, which are all
  worker side.
- **Orchestration is deterministic code** (CLAUDE.md rule 2):
  - Agents never decide gate outcomes. The review verdict, the Sonar verdict and triage routing are plain code over
    validated JSON.
  - LLMs only return validated JSON: the `submit_review` action and the triage reply.
- **Reports and API responses are untrusted input.** This covers `report-task.txt`, Sonar JSON and the review
  submission:
  - every input has a size cap;
  - URLs inside reports are never followed;
  - ids are validated before use.
- **Secrets.** The Sonar token is read from `SDLC_SONAR_TOKEN_FILE` at gate time.
  - It goes to Gradle as a file path (`-PsdlcSonarTokenFile=<path>`); the init script reads the file.
  - It goes to the Web API as an `Authorization: Bearer` header.
  - It never appears in argv, an environment variable, a log line, an artifact, a prompt, or an exception message.
- **The scan always targets `SDLC_SONAR_URL`.** The host, project key and coverage report path are passed as
  `-Dsonar.*` system properties, which take precedence over anything the target repo's build sets. The token is never
  sent anywhere else.
- **Default tests stay offline.**
  - Sonar API tests use `httpx.MockTransport`.
  - Agent tests use `TestLLM` or `FakeRunner`.
  - Real-server tests carry `@pytest.mark.sonar` (opt-in with `SDLC_SONAR_TESTS=1`) plus `java`.
  - Real-LLM tests keep `llm`.
- **Stages stay optional, as in M4:**
  - Without `SDLC_LLM_MODEL`, Review passes as `review: skipped (agent stages off)`.
  - Without `SDLC_SONAR_URL`, Sonar passes as `sonar: skipped (SDLC_SONAR_URL not set)`.
  - The existing launcher, API and CLI tests stay unchanged.
- `mypy --strict`, ruff clean, line length 120. Branch `m5-review-sonar`. No push.

## Design decisions this plan makes

1. **Review is an agent stage handler.** `run_worker` now calls the stage's handler when there is one, and the gate
   runner only for gate stages without a handler (before M5 the gate runner always won). `RETRY_TARGET[REVIEW]` stays
   `IMPLEMENT`, with the `review` retry cap. Task 4 makes this change.
2. **The reviewer answers through a `submit_review` tool, not a file and not free text.**
   - The reviewer is read-only, so it cannot write `.sdlc/review.json`.
   - The tool's action is the review schema, so the SDK rejects malformed arguments with an error observation and
     the agent corrects itself.
   - Our executor also requires the criteria ids to be exactly the plan's acceptance-criteria ids.
   - The executor writes the validated JSON to `<state>/review-<attempt>.json`. That file is outside the repo and
     worker code reads it back.
3. **Read-only reviewer.**
   - Profile `read_only: true` binds `writable=()`.
   - Tools: `file_editor` (only `view` passes the policy), `glob`, `grep`, `submit_review`. No `run_command`.
   - The prompt carries the request, the plan, the base SHA, the changed paths and the diff against the run base
     (`Workspace.diff_text`, capped at 100,000 characters, with a note when truncated).
   - Each review attempt is a fresh conversation that does not see earlier reviews (§4: fresh context).
4. **Review verdict.**
   - **Fail:** any finding with `severity: "blocking"`, or any criterion with `status: "not_met"`.
   - **Feedback:** lists only those.
   - **Suggestions:** information only. They stay in the `review-<attempt>.json` artifact.
5. **No submission.** If the reviewer finishes without a valid submission, the handler runs one fresh retry in the
   same stage (`REVIEW_ATTEMPTS = 2`). After that the stage fails with `review: no review submitted`, so the run is
   `FAILED`, like `agent stopped`. Token usage of both attempts is summed.
6. **The Sonar token is needed on Community too.** It supersedes the decision log's "no token": the local server
   keeps Force user authentication on.
   - The token comes from `SDLC_SONAR_TOKEN_FILE`.
   - It is read at gate time, so rotating it needs no restart.
   - Dev uses an analysis or user token stored in a 0600 file (`dev-setup.md`).
7. **Gradle scan through our init script** (`app/stacks/resources/sonar-init.gradle`):
   - It applies the pinned plugin only when `-PsdlcSonarApply=true`. Python sets that flag when neither
     `build.gradle` nor `build.gradle.kts` mentions `org.sonarqube`; otherwise the repo's own plugin runs, as on CI.
   - It sets `sonar.token` from the token file through `pluginManager.withPlugin('org.sonarqube')`.
   - These are passed as `-D` system properties:
     - `sonar.host.url`;
     - `sonar.projectKey`;
     - `sonar.coverage.jacoco.xmlReportPaths` (the pack's coverage report path);
     - `sonar.branch.name` (Enterprise only).
   - Tasks: `test jacocoTestReport sonar`. Gradle's up-to-date checks make the repeat cheap, and compiled classes
     plus the JaCoCo XML are always fresh.
8. **Maven Sonar scan is deferred.** There is no way to hand Maven the token without argv, an environment variable or
   a second copy of the secret. `JavaPack.sonar_scan(...)` raises `ValueError("sonar scan is not supported for maven
   yet")`, so the stage fails with a clear error. §16 keeps the open question for Maven.
9. **`report-task.txt`** (`build/sonar/report-task.txt`, deleted before the scan like every gate report):
   - Only `ceTaskId` is read. It must match `^[A-Za-z0-9_-]{1,64}$`.
   - The file is capped at 64 KB.
   - `serverUrl`, `ceTaskUrl` and `dashboardUrl` are ignored; the server is always `SDLC_SONAR_URL`.
10. **Changed-line filter.**
    - Line issues: an issue is kept when any line of its `textRange` (`startLine`…`endLine`, or `line`) is a
      changed line of its file.
    - File-level issues (no line): kept when the file was added by the run (`ChangedPath.status == "A"`).
    - File path: from the response's `components[].path` for the issue's `component`, falling back to the key
      after `"<projectKey>:"`.
    - Scope: all types and severities. Resolved issues (accepted, false positive, fixed) do not count, because the
      query uses `resolved=false`.
    - Paging: `ps=500` up to 20 pages (10,000 issues). If the server reports more, the gate fails with
      `sonar: too many open issues to read (<total>)`.
11. **Hotspots** on changed lines never fail the gate. They are written to `sonar-hotspots-<attempt>.md` as an
    artifact for the pre-PR approval (M6). An HTTP 403 is tolerated with a warning log line, since analysis tokens
    cannot read hotspots.
12. **Server errors are stage errors, not code feedback.** These raise `SonarError`, so the run is `FAILED` with a
    clear summary that contains no token:
    - unreachable server, 401 or 403 on issues;
    - background task `FAILED` or `CANCELED`;
    - timeout (`SDLC_SONAR_TASK_TIMEOUT_S`, default 300);
    - lock timeout.

    A broken scan command (non-zero exit, no `report-task.txt`) is a gate failure with the output tail, like the
    build gate.
13. **Per-repository lock.** The lock is `fcntl.flock` on `<repo cache dir>/sonar.lock`, held from the scan until
    the issues are read. Waiting polls with `LOCK_NB` every 1 s up to `build_timeout_s`.
14. **Scan outputs.** The pack lists the scanner's working directories in the repo root (`.sonar`, `.scannerwork`).
    Worker code deletes them after the scan, whatever happens; otherwise the checkpoint's `add -A` would stage them.
15. **Branch coverage.** Optional, with `coverage.branches: true`. JaCoCo `mb`/`cb` per line feed Sonar's formula:
    `(covered lines + covered branches) / (executable lines + branches)` over the changed lines. Feedback names lines
    with missed branches, e.g. `line 12 (1 of 2 branches)`.
16. **Coverage threshold vs Sonar.** When `project_status` lists a `new_coverage` condition whose `errorThreshold` is
    above `coverage.threshold × 100`, the gate logs a warning and still decides only on issues.
17. **Triage** (opt-in, `optional_gates.triage: true`):
    - It applies only to failed BUILD gates. Style and coverage failures are always the implementer's.
    - One `LLM.completion` call returns `{category, reason}`.
    - `impl_bug`: normal retry; the reason goes into the feedback.
    - `test_bug`, `spec_ambiguity`, `env_issue`: `ESCALATED` with `triage: <category>: <reason>`. Human routes come
      in M6.
    - Invalid output or an error: normal routing, with a warning log line.
    - The §3 "red gate" wording is corrected in Task 10: a failed red gate retries Tests, where triage has nothing
      to route.
18. **Sonar project key.** `sonar.project_key` comes from the repo config. The default is the repository URL's last
    path segment without `.git`; characters outside `[A-Za-z0-9_.:-]` become `-`. A purely numeric key gets the
    prefix `sdlc-`.
19. **Enterprise is stubbed.** `SDLC_SONAR_EDITION=enterprise` adds `-Dsonar.branch.name=<run branch>` to the scan
    and `branch=<run branch>` to the issue, hotspot and quality-gate reads. Unit-tested only; no server.

## Review Focus

1. **The repo tries to redirect the scan.** Its `build.gradle` sets `sonar { properties { property 'sonar.host.url',
   'https://team-sonar' } }`, or `gradle.properties` holds `systemProp.sonar.host.url`. The argv still carries
   `-Dsonar.host.url=<SDLC_SONAR_URL>`. The API reads ignore the URLs in `report-task.txt`. Tests:
   `test_sonar_scan_forces_host_and_key` (Task 7), `test_report_task_ignores_urls` (Task 6).
2. **Hostile `report-task.txt` or Sonar JSON:**
   - a 10 MB file;
   - no `ceTaskId`, or `ceTaskId=../x&id=y`;
   - an issue with no line, or a `textRange` spanning changed and unchanged lines;
   - a component outside the repo;
   - `total` = 50,000.

   Each gives a precise gate failure or is ignored, with no request built from unvalidated text. Tests:
   `test_parse_report_task_rejects`, `test_issue_filter_*` (Task 6), `test_issues_paging_cap` (Task 5).
3. **The reviewer misbehaves:**
   - it tries `file_editor create` or a write to `src/main/...`: denied;
   - it submits criteria ids that do not match the plan: error observation, the agent resubmits;
   - it never submits: one retry, then `review: no review submitted`.

   Tests: `test_reviewer_cannot_write_in_conversation`, `test_submit_review_criteria_mismatch` (Task 2),
   `test_review_stage_retries_once_without_submission` (Task 4).
4. **Sonar server problems:**
   - unreachable;
   - 401;
   - background task `FAILED`;
   - task still `PENDING` past the timeout.

   Each ends the stage as an error (run `FAILED`, summary names the problem), never an Implement loop, and no
   message contains the token. Test: `test_sonar_gate_server_errors` (Task 8).
5. **Two runs on the same repo scan at once.** The second waits for the lock and reads its own analysis. A lock held
   past the timeout is a stage error. Test: `test_sonar_lock_serializes` (Task 8).

---

### Task 1: Branch coverage in the coverage gate

**Files:**
- Modify: `app/gates/reports/jacoco.py`, `app/gates/diffcov.py`, `app/gates/gates.py` (`_coverage_verdict`,
  `GateContext`), `app/core/repo_config.py` (`CoverageConfig`), `app/worker/gating.py` (`_gate_context`)
- Test: `tests/gates/test_reports.py`, `tests/gates/test_diffcov.py`, `tests/gates/test_gates.py`,
  `tests/core/test_repo_config.py` (or wherever `RepoConfig` is tested today)

**Interfaces:**
- Produces:
  - `JacocoLine` (frozen dataclass): `covered: bool`, `branches: int = 0`, `covered_branches: int = 0`.
  - `parse_jacoco(path) -> dict[str, dict[int, JacocoLine]]`, reading `mb` and `cb`. Both default to 0; a
    non-integer gives `ReportRejected`.
  - `diff_coverage(changed, report, source_roots, *, branches: bool = False) -> DiffCoverage`:
    - `DiffCoverage` gains `missed_branches: dict[str, dict[int, tuple[int, int]]]`, mapping path → line →
      (covered, total), for lines with a missed branch.
    - With `branches`, `covered` and `executable` add the branch counts (decision 15).
  - `CoverageConfig.branches: bool = False`, and `GateContext.branches: bool = False`, filled from the config.
  - Feedback: a section `Changed lines with missed branches:` with `- path: line 12 (1 of 2 branches)`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_parse_jacoco_reads_branches()  # fixture line nr=7 mi=0 ci=3 mb=1 cb=1 -> JacocoLine(True, 2, 1)
def test_diff_coverage_counts_branches()  # 2 changed lines, line 7 covered with 1/2 branches, line 8 uncovered no branches
                                         # branches=False -> 1/2; branches=True -> (1 + 1) / (2 + 2) = 0.5, missed_branches {path: {7: (1, 2)}}
def test_diff_coverage_branches_off_ignores_mb()  # same data, branches=False -> missed_branches empty
def test_coverage_gate_feedback_names_missed_branches(tmp_path)  # branches=True, threshold 0.9 -> failed; feedback contains "line 7 (1 of 2 branches)"
def test_repo_config_coverage_branches_default_false()
```

- [ ] **Step 2: Run** `uv run pytest tests/gates tests/core -q`. Expected: FAIL on the new tests.
- [ ] **Step 3: Implement.** Update the existing callers and tests of `parse_jacoco` to read `.covered`.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** `feat: optional branch coverage in the coverage gate`.

---

### Task 2: Review schema, `submit_review` tool, read-only profiles

**Files:**
- Create: `app/agents/review.py`
- Modify: `app/agents/openhands/tools.py`, `app/agents/profiles.py`, `app/agents/openhands/runner.py` (passes the new
  profile fields to `tool_specs`)
- Test: `tests/agents/test_review_schema.py`, `tests/agents/test_tools.py`, `tests/agents/test_profiles.py`

**Interfaces:**
- Produces, in `app/agents/review.py` (all `extra="forbid"`):
  - `ReviewFinding`:
    - `severity: Literal["blocking", "suggestion"]`;
    - `file: str` (max 500, `""` for a general finding);
    - `line: int | None` (≥ 1);
    - `title: str` (1–200);
    - `detail: str` (≤ 2000, default `""`).
  - `CriterionVerdict`:
    - `id`, pattern `^AC-[1-9][0-9]{0,2}$`;
    - `status: Literal["met", "not_met"]`;
    - `evidence: str` (≤ 1000, e.g. a test name or `file:line`).
  - `ReviewDoc`:
    - `summary: str` (1–2000);
    - `criteria: list[CriterionVerdict]` (≤ 30, unique ids);
    - `findings: list[ReviewFinding]` (≤ 50).
- Produces, in `tools.py`:
  - `SubmitReviewAction(Action)`, with the same three fields as `ReviewDoc`.
  - `SubmitReviewTool`, registered as `sdlc_submit_review`. Params: `output_path: str`, `criteria_ids: list[str]`.
  - The executor:
    - It builds `ReviewDoc` from the action.
    - It checks that the set of criterion ids equals `criteria_ids`. On a mismatch it returns an error observation
      `criteria must be exactly: AC-1, AC-2 (missing: AC-2; unknown: AC-9)` and writes nothing.
    - Otherwise it writes `doc.model_dump_json()` to `output_path`, creating the parent directory, and returns
      `review recorded; call finish`.
  - `tool_specs(...)` gains `review_output: Path | None = None` and `criteria_ids: Sequence[str] = ()`.
    `submit_review` without `review_output` raises `ValueError`.
- Produces, in `profiles.py`:
  - `ToolName` gains `"submit_review"`.
  - `AgentProfile` gains `read_only: bool = False` and the runtime fields `review_output: str | None = None` and
    `criteria_ids: tuple[str, ...] = ()`.
  - `bind(...)` gains the keywords `review_output: str | None = None` and `criteria_ids: tuple[str, ...] = ()`.
    When `read_only` is true it forces `writable=()`.
  - A profile with `read_only: true` and `run_command` in `tools` fails validation.

- [ ] **Step 1: Write the failing tests.**

```python
def test_review_doc_rejects_extra_keys_and_duplicate_criteria()
def test_submit_review_writes_validated_json(tmp_path)  # executor called directly with a valid action -> file holds ReviewDoc JSON; observation not error
def test_submit_review_criteria_mismatch(tmp_path)  # criteria_ids ["AC-1","AC-2"], action has AC-1, AC-9 -> error observation naming missing AC-2 and unknown AC-9; no file
def test_read_only_profile_binds_no_writes()  # read_only=True, bind(writable=("src/main/**",)) -> writable == ()
def test_read_only_profile_rejects_run_command()
def test_reviewer_cannot_write_in_conversation(tmp_path)
    # OpenHandsRunner + TestLLM: file_editor create src/main/X.java -> denied observation, file absent;
    # then submit_review (AC-1 met) -> review file written; then finish -> status finished
```

- [ ] **Step 2: Run** `uv run pytest tests/agents -q`. Expected: FAIL on the new tests.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** `feat: review schema, submit_review tool and read-only profiles`.

---

### Task 3: `Workspace.diff_text` and the review verdict

**Files:**
- Create: `app/gates/review.py`
- Modify: `app/workspace/base.py`, `app/workspace/git.py`, `tests/worker/fakes.py` (`FakeWorkspace.diff_text`
  returns `""`)
- Test: `tests/workspace/test_git.py` (or the existing git workspace test file), `tests/gates/test_review_gate.py`

**Interfaces:**
- Produces:
  - `Workspace.diff_text(base: str, *, max_chars: int) -> tuple[str, bool]`: the text and whether it was truncated.
    - It runs `git diff --no-ext-diff --no-textconv --no-color --no-renames <base> HEAD`, decoded with
      `errors="replace"`.
    - Binary files show up as git's `Binary files … differ`.
  - `review_verdict(doc: ReviewDoc) -> GateResult` (gate `"review"`):
    - Pass summary: `review: 0 blocking, <s> suggestion(s); <m>/<n> criteria met`.
    - Fail summary: `review: <b> blocking finding(s), <k> criteria not met`.
    - Feedback section `## Review`, with lines `- <file>:<line>: <title> — <detail>` (just `<file>` without a line;
      `(general)` for no file) and `- <AC id> not met: <evidence>`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_diff_text_against_base(tmp_path)  # git repo, base commit, change a file + add a file, checkpoint -> both in text, truncated False
def test_diff_text_truncates(tmp_path)  # max_chars=100 -> len(text) <= 100, truncated True
def test_review_verdict_passes_with_suggestions_only()
def test_review_verdict_fails_on_blocking_finding()  # feedback lists file:line, title, detail
def test_review_verdict_fails_on_not_met_criterion()  # feedback "- AC-2 not met: no test for blank name"
def test_review_verdict_feedback_excludes_suggestions()
```

- [ ] **Step 2: Run** `uv run pytest tests/workspace tests/gates/test_review_gate.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** `feat: workspace diff text and review verdict`.

---

### Task 4: Review stage handler; handlers before the gate runner

**Files:**
- Create: `app/agents/profiles/reviewer.yaml`, `app/agents/prompts/reviewer.md`
- Modify: `app/worker/agent_stages.py`, `app/worker/pipeline.py`, `app/worker/gating.py` (`make_gate_runner`: REVIEW
  skipped)
- Test: `tests/worker/test_agent_stages.py`, `tests/worker/test_stage_outcomes.py`, `tests/agents/test_profiles.py`

**Interfaces:**
- Consumes: Tasks 2–3; `check_plan(root)` (M4).
- Produces:
  - `reviewer.yaml`: `role: reviewer`, `version: 1`, `prompt: reviewer.md`,
    `tools: [file_editor, glob, grep, submit_review]`, `max_iterations: 60`, `read_only: true`.
  - `reviewer.md` covers:
    - the role: read-only, fresh eyes;
    - for each acceptance criterion: is it implemented, and is there a test that would fail without it;
    - blocking means a correctness bug, a security issue, an unmet criterion, a test that cannot fail, or a change
      outside the request;
    - style is not blocking (Checkstyle and Sonar check it);
    - call `submit_review` exactly once, then `finish`.
  - `REVIEW_ATTEMPTS = 2`; `MAX_REVIEW_DIFF_CHARS = 100_000`.
  - `review_prompt(ctx: StageContext, diff: str, truncated: bool, criteria_ids: Sequence[str]) -> str`, with the
    sections `# Request`, `# Plan (.sdlc/plan.json)`, `# Run base` (the SHA), `# Changed files` (one path per line),
    `# Diff` (fenced, plus a truncation note) and `# Criteria to judge` (`AC-1, AC-2`).
  - `_review_stage(deps) -> StageHandler`. Per attempt `i`:
    - it runs the reviewer with `review_output = <state>/review-<ctx.attempt>-<i>.json`;
    - when the agent finishes and the file exists, it reads the file with `ReviewDoc.model_validate_json`, stores the
      artifact `review-<ctx.attempt>.json`, and returns `StageOutcome(report, review_verdict(doc))` with the usage
      summed over the attempts;
    - an agent that did not finish gives a failed report `agent stopped: …` with no retry;
    - no file after `REVIEW_ATTEMPTS` gives a failed report `review: no review submitted`.
  - `make_agent_handlers` adds `Stage.REVIEW`.
  - `run_worker`: a handler for the stage wins, then the gate runner for `GATE_STAGES`, then `dummy_stage`.
  - `make_gate_runner`: REVIEW returns passed `review: skipped (agent stages off)`.
  - `_run_agent` binds `review_output` and `criteria_ids` when the profile has `submit_review`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_reviewer_profile_loads()  # read_only, tools without run_command
def test_review_prompt_contains_diff_and_criteria(tmp_path)  # "# Diff", the diff text, "AC-1, AC-2", truncation note when truncated
def test_review_stage_passes(tmp_path)  # FakeRunner writes a review file (all met, one suggestion) -> StageOutcome passed; artifact review-1.json; usage on report
def test_review_stage_blocking_is_gate_verdict(tmp_path)  # blocking finding -> StageOutcome with failed gate "review"
def test_review_stage_retries_once_without_submission(tmp_path)  # 1st run writes nothing, 2nd writes -> passed, runner called twice, tokens summed
def test_review_stage_no_submission_fails(tmp_path)  # never writes -> failed report "review: no review submitted", no gate
def test_review_profile_bound_read_only(tmp_path)  # FakeRunner records profile.writable == () and criteria_ids from the plan
def test_handler_wins_over_gate_runner(tmp_path)  # run_worker with gate_runner and a REVIEW handler -> the handler ran for REVIEW, the gate runner for BUILD
def test_review_failure_routes_to_implement(tmp_path)  # REVIEW handler returns a failed gate once -> queue resumes at IMPLEMENT; feedback addressed to IMPLEMENT
```

- [ ] **Step 2: Run** `uv run pytest tests/worker tests/agents -q`. Expected: FAIL on the new tests.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** `feat: review stage with a read-only reviewer agent`.

---

### Task 5: Sonar Web API client

**Files:**
- Create: `app/gates/sonar_api.py`
- Test: `tests/gates/test_sonar_api.py`

**Interfaces:**
- Produces:
  - `SonarError(Exception)`. Messages name the endpoint and the status, never the token.
  - `SonarIssue` (frozen dataclass): `key`, `rule`, `message`, `path: str | None`, `start_line: int | None`,
    `end_line: int | None`, `severity: str`.
    - `severity` is the highest `impacts[].severity`, or else `severity`, or else `""`.
  - `SonarHotspot` (frozen dataclass): `key`, `rule`, `message`, `path`, `line: int | None`.
  - `SonarClient(base_url: str, token: SecretStr, *, transport: httpx.BaseTransport | None = None,
    timeout_s: float = 30)`. It uses `httpx.Client` with an `Authorization: Bearer` header and refuses redirects.
    Methods:
    - `wait_for_task(task_id: str, *, timeout_s: float, poll_s: float = 2.0) -> None` uses `api/ce/task?id=`.
      `SUCCESS` returns. `FAILED` or `CANCELED` raise `SonarError("analysis task FAILED: <errorMessage>")`. Past the
      timeout it raises `SonarError("analysis task still PENDING after 300s")`.
    - `open_issues(project_key: str, branch: str | None) -> tuple[list[SonarIssue], int]` uses
      `api/issues/search` with `componentKeys`, `resolved=false`, `ps=500` and `p=1..20`. It returns the issues and
      the server's `total`, and stops reading at 20 pages.
    - `hotspots(project_key: str, branch: str | None) -> list[SonarHotspot] | None` uses `api/hotspots/search` with
      `project`, `ps=500`. It returns `None` on 403.
    - `quality_gate(project_key: str, branch: str | None) -> tuple[str, float | None]` uses
      `api/qualitygates/project_status`. It returns the status and the `new_coverage` `errorThreshold`, or `None`.
  - Response bodies over 10 MB raise `SonarError("response too large")`. Non-JSON or wrongly shaped JSON raises
    `SonarError`.

- [ ] **Step 1: Write the failing tests** (`httpx.MockTransport`):

```python
def test_wait_for_task_polls_until_success()  # PENDING, IN_PROGRESS, SUCCESS; poll_s=0
def test_wait_for_task_failed_and_timeout()
def test_open_issues_maps_paths_from_components()  # component "k:src/main/A.java" with components[].path; impacts severities -> highest
def test_issues_paging_cap()  # total 50000, every page full -> 20 requests, total 50000 returned
def test_hotspots_403_is_none()
def test_quality_gate_reads_new_coverage()  # conditions [{metricKey: new_coverage, errorThreshold: "80"}] -> ("OK", 80.0)
def test_client_errors_never_contain_token()  # 401 and ConnectError -> SonarError; the token string not in str(exc)
def test_bearer_header_and_branch_param()  # branch="agent/wi-1" -> branch query param on issues and quality gate
```

- [ ] **Step 2: Run** `uv run pytest tests/gates/test_sonar_api.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** `feat: SonarQube Web API client`.

---

### Task 6: Sonar verdict: report task, changed-line filter, feedback

**Files:**
- Create: `app/gates/sonar.py`
- Test: `tests/gates/test_sonar_verdict.py`

**Interfaces:**
- Consumes: Task 5's dataclasses.
- Produces:
  - `MAX_REPORT_TASK_BYTES = 64 * 1024`; `TASK_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")`;
    `MAX_ISSUES = 10_000`.
  - `parse_report_task(path: Path) -> str`, which returns `ceTaskId`.
    - It refuses symlinks and files over the cap, raising `ReportRejected`.
    - It parses `key=value` lines.
    - A missing or invalid id raises `ReportRejected("report-task.txt has no valid ceTaskId")`.
  - `issues_on_changed_lines(issues, changed: Mapping[str, set[int]], added: set[str]) -> list[SonarIssue]`
    (decision 10).
  - `hotspots_on_changed_lines(hotspots, changed) -> list[SonarHotspot]`.
  - `sonar_verdict(kept: list[SonarIssue], total: int, gate_status: str) -> GateResult` (gate `"sonar"`):
    - `total > MAX_ISSUES` fails with `sonar: too many open issues to read (<total>)`.
    - Pass: `sonar: 0 issue(s) on changed lines (quality gate <status>)`.
    - Fail: `sonar: <n> issue(s) on changed lines`, with the feedback section `## Sonar` and lines
      `- <path>:<line>: <message> [<rule>, <severity>]`, capped at `MAX_FEEDBACK_ITEMS`.
  - `hotspots_md(hotspots) -> str`, the artifact body: `# Security hotspots on changed lines` plus a list.

- [ ] **Step 1: Write the failing tests.**

```python
def test_parse_report_task_reads_id(tmp_path)
def test_parse_report_task_rejects(tmp_path)  # symlink; 10 MB; no ceTaskId; "ceTaskId=../x&id=y" -> ReportRejected each
def test_report_task_ignores_urls(tmp_path)  # serverUrl=https://evil, ceTaskUrl=... -> only the id returned
def test_issue_filter_line_range()  # textRange 10-14, changed {12} -> kept; changed {20} -> dropped
def test_issue_filter_file_level_only_for_added_files()  # line None: kept if path in added, else dropped
def test_issue_filter_ignores_unknown_paths()  # path None or not in changed -> dropped
def test_sonar_verdict_pass_fail_and_cap()
def test_hotspots_on_changed_lines()
```

- [ ] **Step 2: Run** `uv run pytest tests/gates/test_sonar_verdict.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** `feat: sonar verdict on changed lines`.

---

### Task 7: Java pack Sonar scan, settings, repo config

**Files:**
- Create: `app/stacks/resources/sonar-init.gradle`
- Modify: `app/stacks/base.py`, `app/stacks/java.py`, `app/core/settings.py`, `app/core/repo_config.py`,
  `pyproject.toml` (if the package data needs listing so the resource ships)
- Test: `tests/stacks/test_java.py`, `tests/core/test_settings.py`, `tests/core/test_repo_config.py`

**Interfaces:**
- Produces:
  - In `app/stacks/base.py`:
    ```python
    # GateName stays build | style | coverage: the Sonar command comes from sonar_scan, not pack.gate()
    @dataclass(frozen=True)
    class SonarScan:
        gate: GateSpec                  # argv, reports=(report-task.txt path,), timeout
        scan_outputs: tuple[str, ...]   # repo-root directories the scanner leaves behind, deleted after the scan

    # StackPack
    def sonar_scan(self, build_tool: str, root: Path, *, host_url: str, project_key: str, token_file: Path,
                   branch: str | None) -> SonarScan: ...
    ```
  - `JavaPack.sonar_scan` for Gradle builds the argv (decision 7):
    ```
    ./gradlew --no-daemon --console=plain -I <abs path of sonar-init.gradle> -PsdlcSonarTokenFile=<token_file>
      -PsdlcSonarApply=<true|false> -Dsonar.host.url=<host> -Dsonar.projectKey=<key>
      -Dsonar.coverage.jacoco.xmlReportPaths=build/reports/jacoco/test/jacocoTestReport.xml
      [-Dsonar.branch.name=<branch>] test jacocoTestReport sonar
    ```
    - reports: `("build/sonar/report-task.txt",)`; scan outputs: `(".sonar", ".scannerwork")`.
    - Maven raises `ValueError("sonar scan is not supported for maven yet")`.
  - `sonar-init.gradle` pins the plugin `7.6.0.18749`. It applies `org.sonarqube.gradle.SonarQubePlugin` on the
    root project when `sdlcSonarApply == 'true'`. Inside `pluginManager.withPlugin('org.sonarqube')` it sets
    `sonar.token` from the token file (trimmed). It sets no other property.
  - `Settings`:
    - `sonar_url: str | None = None`;
    - `sonar_edition: Literal["community", "enterprise"] = "community"`;
    - `sonar_token_file: Path | None = None`;
    - `sonar_task_timeout_s: float = 300`.

    Blank values count as unset.
  - `RepoConfig`:
    - `sonar: SonarConfig(project_key: str | None = None)`, with the key validated against
      `^[A-Za-z0-9_.:-]{1,400}$` and containing a non-digit;
    - `optional_gates: OptionalGates(triage: bool = False)`.
  - `default_project_key(repository_url: str) -> str` in `app/core/repo_config.py` (decision 18).

- [ ] **Step 1: Write the failing tests.**

```python
def test_sonar_scan_forces_host_and_key(tmp_path)  # argv has -Dsonar.host.url=http://127.0.0.1:9000 and -Dsonar.projectKey=k; no token text in argv
def test_sonar_scan_applies_plugin_only_without_repo_plugin(tmp_path)  # build.gradle with "id 'org.sonarqube'" -> -PsdlcSonarApply=false; without -> true
def test_sonar_scan_branch_param(tmp_path)  # branch="agent/wi-1" -> -Dsonar.branch.name=agent/wi-1; None -> absent
def test_sonar_scan_maven_not_supported(tmp_path)
def test_sonar_init_script_ships()  # the resource exists, pins 7.6.0.18749, reads the property sdlcSonarTokenFile
def test_settings_sonar_blank_is_unset(monkeypatch)
def test_default_project_key()  # "file:///tmp/x/spring-sample.git" -> "spring-sample"; "https://h/o/my repo" -> "my-repo"; "…/123" -> "sdlc-123"
def test_repo_config_sonar_and_triage()
```

- [ ] **Step 2: Run** `uv run pytest tests/stacks tests/core -q`. Expected: FAIL on the new tests.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** `feat: java pack sonar scan through a gradle init script`.

---

### Task 8: The Sonar gate: lock, scan, wait, read, verdict

**Files:**
- Modify: `app/gates/sonar.py` (gate runner part), `app/worker/gating.py`, `tests/conftest.py` (marker `sonar`,
  variable `SDLC_SONAR_TESTS`), `pyproject.toml` (marker)
- Test: `tests/gates/test_sonar_gate.py`, `tests/e2e/test_sonar_e2e.py` (markers `java`, `sonar`)

**Interfaces:**
- Consumes: Tasks 5–7, `run_gate_command` (M3), `repo_cache_dir`, `read_secret_file`.
- Produces:
  - `repo_lock(path: Path, *, timeout_s: float, poll_s: float = 1.0) -> ContextManager[None]`, in `app/gates/sonar.py`.
    It raises `SonarError("sonar lock busy after <n>s")`.
  - `run_sonar_gate(ctx: GateContext, scan: SonarScan, api: SonarClient, *, project_key: str, branch: str | None,
    task_timeout_s: float, lock_path: Path, lock_timeout_s: float, on_hotspots: Callable[[str], None],
    on_warning: Callable[[str], None]) -> GateResult`. It:
    - takes the lock;
    - runs `run_gate_command("sonar", "Sonar", dataclasses.replace(ctx, spec=scan.gate), verdict)`, where `ctx` is
      built with the pack's `build` spec as usual;
    - in `finally`, deletes `scan.scan_outputs` that are directories and not symlinks;
    - the verdict: `parse_report_task`, then `wait_for_task`, `open_issues`, `quality_gate`, `hotspots`;
    - filters with `ctx.workspace.changed_lines(ctx.base_sha)` and the added paths from
      `changed_paths(ctx.base_sha)`;
    - calls `on_hotspots(hotspots_md(...))` when any hotspot is kept and `on_warning` for a 403 on hotspots or a
      coverage threshold below the Sonar condition (decision 16);
    - returns `sonar_verdict(...)`.
    - `SonarError` propagates and becomes a stage error.
  - In `make_gate_runner(pack, *, work_dir, java_home, settings: Settings)`:
    - SONAR with `settings.sonar_url` unset returns passed `sonar: skipped (SDLC_SONAR_URL not set)`.
    - Otherwise it reads the token (`read_secret_file`, which raises on missing or empty) and builds
      `SonarClient(settings.sonar_url, token)`.
    - The project key is `repo_config.sonar.project_key or default_project_key(job.repository_url)`.
    - The branch is `job.run_branch` only on Enterprise.
    - The lock is `repo_cache_dir(work_dir, url) / "sonar.lock"`.
    - Hotspots become the artifact `sonar-hotspots-<attempt>.md`; warnings go to `client.log(..., "warning", ...)`.
    - The keyword-only `settings` parameter is new; update the call sites.

- [ ] **Step 1: Write the failing tests.** Fake `SonarClient` via `MockTransport`; a fake scan writes
  `build/sonar/report-task.txt` and `.sonar/x.json`. The fake scan is a tiny Python script run as argv, like the M3
  gate tests do.

```python
def test_sonar_gate_passes_and_cleans_scan_outputs(tmp_path)  # 0 issues -> passed "sonar: 0 issue(s) on changed lines (quality gate OK)"; .sonar removed
def test_sonar_gate_fails_on_changed_line_issue(tmp_path)  # issue on a changed line -> failed, feedback lists it; issue on an unchanged line ignored
def test_sonar_gate_scan_failure_is_gate_failure(tmp_path)  # scan exits 1, no report-task -> failed with output tail (retryable)
def test_sonar_gate_server_errors(tmp_path)  # unreachable / 401 / task FAILED / timeout -> SonarError raised; token not in message
def test_sonar_gate_hotspots_artifact_and_403_warning(tmp_path)
def test_sonar_gate_warns_on_coverage_threshold_below_sonar(tmp_path)  # threshold 0.75, new_coverage 80 -> on_warning called
def test_sonar_lock_serializes(tmp_path)  # thread A holds the lock; B waits until A releases; a 0.2 s timeout -> SonarError("sonar lock busy …")
def test_gate_runner_skips_sonar_without_url(tmp_path)
def test_gate_runner_skips_review(tmp_path)
# tests/e2e/test_sonar_e2e.py (java, sonar; needs SDLC_SONAR_URL + SDLC_SONAR_TOKEN_FILE)
def test_sonar_gate_on_sample(tmp_path, java_build_cache)
    # copy of the sample, base commit, then add src/main/java/.../Unused.java with an unused private field (java:S1068),
    # checkpoint -> gate failed and feedback names Unused.java; remove the field, checkpoint -> gate passed;
    # git status shows no .sonar/ or .scannerwork/
```

- [ ] **Step 2: Run** `uv run pytest tests/gates/test_sonar_gate.py tests/worker -q`. Expected: FAIL on the new tests.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`, then
  `SDLC_JAVA_TESTS=1 SDLC_SONAR_TESTS=1 uv run pytest -m sonar -q` against the dev server. Expected: all pass.
- [ ] **Step 5: Commit** `feat: sonar gate with per-repository lock`.

---

### Task 9: Optional failure triage on build-gate failures

**Files:**
- Create: `app/agents/triage.py`
- Modify: `app/worker/pipeline.py`, `app/worker/gating.py` (`make_triage`)
- Test: `tests/agents/test_triage.py`, `tests/worker/test_stage_outcomes.py`

**Interfaces:**
- Produces:
  - `Triage` (pydantic, `extra="forbid"`): `category: Literal["impl_bug", "test_bug", "spec_ambiguity",
    "env_issue"]`, `reason: str` (1–1000).
  - `TRIAGE_PROMPT`: a fixed system text. It names the four categories and asks for JSON only.
  - `classify_failure(llm: LLM, *, request: str, feedback_md: str, diff: str) -> tuple[Triage | None, AgentUsage]`:
    - one `llm.completion([system, user])` call;
    - the text is stripped of a ```json fence and validated with `Triage.model_validate_json`;
    - invalid output gives `None`;
    - usage comes from the response metrics;
    - `diff` is capped at 30,000 characters.
  - `TriageFn = Callable[[StageContext, GateResult], tuple[Triage | None, AgentUsage]]`.
  - `run_worker(..., triage: TriageFn | None = None)`. Only on a failed BUILD gate, and only when `triage` is given
    and `config.optional_gates.triage` is true:
    - the triage tokens are added to the run's tokens;
    - `impl_bug` appends `\n## Triage\n\nimpl_bug: <reason>\n` to the feedback and retries as usual;
    - any other category logs and finishes `ESCALATED` with `triage: <category>: <reason>`;
    - `None` or an exception gives a warning log line and the usual routing.
  - `make_triage(settings) -> TriageFn | None`: `None` when `llm_model` is unset. Otherwise it builds an `LLM` per
    call from the settings (key file read at call time, price settings), with
    `diff = ctx.workspace.diff_text(ctx.base_sha, max_chars=30_000)[0]`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_classify_failure_parses_fenced_json()  # TestLLM returns "```json {...} ```" -> Triage
def test_classify_failure_invalid_is_none()  # "maybe a bug" -> None
def test_triage_impl_bug_retries_with_reason(tmp_path)  # failed BUILD + triage impl_bug -> IMPLEMENT queued; feedback contains "impl_bug: …"
def test_triage_test_bug_escalates(tmp_path)  # -> ESCALATED, error "triage: test_bug: …"
def test_triage_off_by_default(tmp_path)  # triage fn given, config without optional_gates.triage -> not called
def test_triage_only_for_build(tmp_path)  # failed STYLE -> not called
def test_triage_exception_routes_normally(tmp_path)
```

- [ ] **Step 2: Run** `uv run pytest tests/agents/test_triage.py tests/worker -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** `feat: optional failure triage on build-gate failures`.

---

### Task 10: Wiring, LLM acceptance, docs

**Files:**
- Modify: `app/launcher/inprocess.py` (`default_worker_fn`: settings into `make_gate_runner`, `triage=make_triage(...)`),
  `tests/e2e/test_llm_pipeline.py`, `docs/architecture.md`, `docs/dev-setup.md`, `.env.example`, `CLAUDE.md`
- Test: `tests/launcher/test_inprocess.py` (or the existing launcher test), `tests/e2e/test_llm_pipeline.py`

**Interfaces:**
- Consumes: everything above.
- Produces:
  - `default_worker_fn`:
    - With `SDLC_LLM_MODEL` set, the handlers include REVIEW and `triage` is wired.
    - Without it: REVIEW and SONAR skip, and the run stays `DONE` as before.
  - The LLM acceptance test (markers `llm`, `java`, `sonar`; needs the Sonar settings):
    - the config sets `{"sonar": {"project_key": "sdlc-e2e-llm"}}`;
    - it asserts `DONE`;
    - REVIEW passed with input tokens > 0 and the artifact `review-*.json` stored;
    - SONAR passed with a summary starting `sonar: 0 issue(s)`;
    - it prints per-stage tokens and cost as in M4.
  - Docs:
    - §3 table and rules: review verdict, triage on build gates, the "red gate" wording fixed.
    - §4: reviewer read-only, `submit_review`, the diff in the prompt.
    - §5.1:
      - token on Community;
      - the Gradle init script and `-D` precedence;
      - only `ceTaskId` read;
      - scan outputs deleted;
      - Maven deferred;
      - hotspots best effort.
    - §13: `coverage.branches`, `sonar.project_key`, `optional_gates.triage`.
    - §16: the Maven token delivery question.
    - §17: an M5 decision line per decision group.
    - `dev-setup.md`, Sonar section:
      - change the admin password into a 0600 file;
      - create a token (an analysis token, or a user token for a `sdlc-bot` user with Execute Analysis and Create
        Projects if hotspots should be readable) into `~/.config/agentic-sdlc/sonar.token`;
      - set `SDLC_SONAR_URL` and `SDLC_SONAR_TOKEN_FILE`.
    - `.env.example`: the four `SDLC_SONAR_*` variables.
    - `CLAUDE.md`: the `-m sonar` command.

- [ ] **Step 1: Write the failing test** `test_default_worker_fn_wires_review_and_sonar_skip(tmp_path)`. With LLM
  settings and a fake runner factory, REVIEW goes through the handler. Without the Sonar URL, SONAR reports
  `sonar: skipped`.
- [ ] **Step 2: Run** `uv run pytest tests/launcher -q`. Expected: FAIL.
- [ ] **Step 3: Implement the wiring and docs.**
- [ ] **Step 4: Run:**
  - `uv run pytest -q`;
  - `uv run ruff check . && uv run ruff format --check . && uv run mypy app`;
  - `SDLC_JAVA_TESTS=1 uv run pytest -m java -q`;
  - `SDLC_JAVA_TESTS=1 SDLC_SONAR_TESTS=1 uv run pytest -m sonar -q`.

  Expected: all pass. Then the paid acceptance run,
  `SDLC_LLM_TESTS=1 SDLC_JAVA_TESTS=1 SDLC_SONAR_TESTS=1 uv run pytest -m llm -s`. Expected: `DONE`, with review
  and Sonar green.
- [ ] **Step 5: Commit** `feat: wire review, sonar and triage; docs for M5`.
