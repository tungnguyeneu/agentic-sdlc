# M2 — Workspace and Git Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A run clones its repository, works on its own branch, and ends every dummy stage with a verified checkpoint
commit whose SHA is recorded. A diff gate rejects forbidden paths and history rewrites. The workspace can squash and
push through a pre-push gate, and the control plane can open a pull request on Gitea.

**Architecture:**
- **Workspace (worker side).** `app/workspace/` holds the `Workspace` protocol and `GitWorkspace`, which runs the
  `git` CLI through one helper. The helper always passes `-c core.hooksPath=/dev/null` and an isolated environment
  (no global or system config).
- **Gates.** `app/gates/` holds generic gates as plain code: the diff gate (path allowlist, protected files,
  symlinks, history rewrite) and the secret scan. The pre-push gate composes them.
- **Pipeline.** `app/worker/pipeline.py` clones, creates the run branch, then after each stage stages the changes,
  runs the diff gate against the last checkpoint, and commits the checkpoint.
- **SCM (control plane only).** `app/scm/` holds `ScmClient` and `GiteaClient` (httpx).

**Tech Stack:** Python 3.12, `git` CLI (2.53 on the dev machine; use only long-stable flags), httpx, pytest. No new
dependencies.

**Spec:** `docs/roadmap.md` (M2), `docs/architecture.md` §3 (rules, protected files), §5, §7, §11, §12.1–§12.2,
`CLAUDE.md`.

## Global Constraints

- No new dependencies: use the `git` CLI through `subprocess` (no GitPython) and httpx for Gitea.
- **Every git command run by worker code** goes through `app/workspace/gitcmd.py::git()`. It passes
  `-c core.hooksPath=/dev/null` and runs with an isolated environment: `GIT_CONFIG_GLOBAL=/dev/null`,
  `GIT_CONFIG_NOSYSTEM=1`, `GIT_TERMINAL_PROMPT=0`, `HOME=<state dir>`, `LC_ALL=C`, and `PATH` from the parent.
  No other variables pass through.
- Secrets never appear in argv, environment variables, git config, remote URLs, logs or exception messages. The push
  token reaches git only through a `GIT_ASKPASS` script that reads a token **file** at push time.
- The worker never touches the database: `app/workspace/` and `app/gates/` join the import ban enforced by
  `tests/test_architecture.py`. `app/scm/` is control-plane only and is banned from `app/worker/`, `app/workspace/`
  and `app/gates/`.
- Repository URLs allowed: `https://`, `http://`, `ssh://`, `file://`. No scp-like `user@host:path`, no
  `ext::`/`fd::`, no leading `-`, no password in the URL. Git argv always puts `--` before URLs and paths.
- `mypy --strict`, ruff clean, line length 120. Branch `m2-workspace-git`.
- **No push in the pipeline yet.** Push needs the mandatory human approval (architecture §6), which comes in M6. M2
  builds and tests `push()` and the pre-push gate against local bare repositories only.

## Design decisions this plan makes

1. **Run branch:** `agent/wi-<work_item_id>`, one per work item. The control plane sets it on `work_item.branch` when
   the run is created. §7 says the jobs of a work item share one branch and PR; §11's `agent/<work-item>-<run>` would
   give every run its own branch. Task 6 updates §11.
2. **The sample Spring Boot repo moves to M3.** It can't be verified without the JDK and the gates. M2 tests use a
   bare repository built by a fixture, with the same layout (`build.gradle`, `src/main/java/...`,
   `src/test/java/...`, `Jenkinsfile`, `.gitattributes`).
3. **Dummy stages write `.sdlc/dummy/<stage>.md`** so every stage produces a checkpoint commit. The M2 allowlist for
   every stage is `(".sdlc/**",)`. Real per-stage allowlists come from the stack pack in M3; the pipeline takes them
   as a parameter.
4. **Checkpoint flow per stage:**
   1. The handler runs.
   2. `stage_all()`.
   3. The diff gate runs on the staged diff against the last checkpoint.
   4. On failure: `reset_to(last checkpoint)`, the stage fails, and the run is `FAILED` (no retry loop until M3).
   5. On success: `commit_checkpoint()`. It commits only if there are staged changes; otherwise it returns `HEAD`.
5. **Always-protected paths (generic, any stack):** `.gitmodules`, `.gitattributes`, `Jenkinsfile`, `.github/**`,
   `.gitea/**`, `.gitlab-ci.yml`, `azure-pipelines.yml`, `bitbucket-pipelines.yml`, `.sdlc/config.yaml`. Stack-specific
   protected files come from the pack in M3.
6. **Glob syntax** for allowlists: `**` matches any characters including `/`; `*` and `?` do not cross `/`.
   Matching is case-sensitive against the repo-relative POSIX path.
7. **Workspace location (in-process):** `<settings.work_dir>/runs/<run_id>/repo` and `.../state`. The default
   `work_dir` is `~/.cache/agentic-sdlc`. Workspaces are kept after the run for inspection; cleanup comes later.
8. **Carried over from the M1 review:**
   - URL and branch validation in `app/core/validation.py`, used by the API and again by `clone()`.
   - A terminal transition closes any `running` stage result: it becomes `failed`, with `ended_at` set and the summary
     `run ended: <STATUS>`.
9. **Git identity for checkpoint commits:** `settings.git_author_name` (`sdlc-bot`) and `settings.git_author_email`
   (`sdlc-bot@localhost`), passed with `-c user.name=… -c user.email=…`.

## Review Focus

1. **Hooks must never run.** An agent may write `.git/hooks/pre-commit` or set a repo-local `core.hooksPath`. Worker
   git commands must never run either. Test: `test_hooks_never_run` (Task 2).
2. **The user's own git config must not leak in.** A global `~/.gitconfig` with `commit.gpgsign=true`, aliases or a
   credential helper must not change worker git behaviour. Test: `test_global_git_config_is_ignored` (Task 2).
3. **Hostile file names** in a diff: spaces, a leading `-`, non-ASCII, or a newline in the name. Each one must be
   parsed as one path and checked. Test: `test_hostile_file_names_are_checked` (Task 3).
4. **The push token never leaks.** It must not reach `.git/config`, the remote URL, argv, the environment of the git
   process, or the error text of a failed push. Tests: `test_push_token_never_leaks` and
   `test_push_failure_message_has_no_token` (Task 4).
5. **Hostile repository URLs and branch names:**
   - URLs: `ext::sh -c touch% /tmp/x`, `--upload-pack=touch /tmp/x`, `-u`, `git@host:x.git`,
     `https://u:p@host/x.git`.
   - Branches: `-x`, `a..b`, `a.lock`, `.hidden`.

   All are rejected with 422 at the API and again by `clone()`, before any git process starts. Tests:
   `test_validation_rejects_hostile_input` (Task 1) and `test_clone_rejects_hostile_url_without_running_git` (Task 2).

---

### Task 1: Validation, run branch name, closing open stages

**Files:**
- Create: `app/core/validation.py`
- Modify: `app/api/schemas.py`, `app/core/runs.py`
- Test: `tests/core/test_validation.py`, `tests/core/test_runs.py`, `tests/api/test_runs.py`, `tests/api/test_repositories.py`

**Interfaces:**
- Produces:
  - `class InvalidInput(ValueError)`.
  - `validate_repo_url(url: str) -> str`: returns the URL unchanged or raises `InvalidInput`. Rules:
    - The scheme must be `https`, `http`, `ssh` or `file`.
    - Reject a leading `-`, any `::` (the `ext::` and `fd::` transports), a password in the userinfo, an
      `http(s)` URL with any userinfo, a URL with no host (except `file`), and whitespace or control characters.
  - `validate_branch_name(name: str) -> str`: a subset of `git check-ref-format --branch`. Rules:
    - Characters must match `[A-Za-z0-9._/-]`; length 1–255.
    - Reject a leading `-` or `/`, a trailing `/`, `.` or `.lock`, `..`, `//`, `@{`, and any component starting
      with `.`.
  - `run_branch_name(work_item_id: int) -> str` returns `f"agent/wi-{work_item_id}"`.
  - `RunService.create_run` sets `work_item.branch = run_branch_name(work_item.id)`.
  - `RunService.transition` with a terminal target closes open stage results (design decision 8).
  - `RepositoryCreate.url` and `RunCreate.base_branch` use these validators (`AfterValidator`). This replaces
    `BRANCH_PATTERN`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/core/test_validation.py
@pytest.mark.parametrize("url", ["https://localhost:3000/sdlc/x.git", "http://localhost:3000/sdlc/x.git",
                                 "ssh://git@localhost:2222/sdlc/x.git", "file:///tmp/r.git"])
def test_valid_urls(url): assert validate_repo_url(url) == url
@pytest.mark.parametrize("url", ["ext::sh -c touch% /tmp/x", "--upload-pack=touch /tmp/x", "-u", "git@host:x.git",
                                 "https://u:p@host/x.git", "https://u@host/x.git", "ftp://h/x", "file://", "/tmp/r.git",
                                 "https://host/x\n.git", "fd::17"])
def test_validation_rejects_hostile_input(url): with pytest.raises(InvalidInput): validate_repo_url(url)
@pytest.mark.parametrize("name", ["main", "release/1.2", "agent/wi-7", "feature_x"])
def test_valid_branches(name): ...
@pytest.mark.parametrize("name", ["-x", "a..b", "a.lock", ".hidden", "a/.b", "a/", "/a", "a//b", "a b", "a@{1}", "", "x"*256])
def test_invalid_branches(name): ...
def test_run_branch_name(): assert run_branch_name(7) == "agent/wi-7"
# tests/core/test_runs.py (add)
def test_create_run_sets_run_branch(...)           # run.job.work_item.branch == f"agent/wi-{work_item.id}"
def test_terminal_transition_closes_open_stage(...) # start_stage(PLAN) then transition(FAILED): stage status "failed", ended_at set, summary "run ended: FAILED"
# tests/api (add)
def test_hostile_url_422(...)                       # POST /api/repositories with "ext::sh -c x" and "--upload-pack=x" -> 422
def test_hostile_branch_422(...)                    # base_branch "a..b", "a.lock" -> 422
```

- [ ] **Step 2: Run** `uv run pytest tests/core tests/api -q`. Expected: FAIL (`ModuleNotFoundError: app.core.validation`).
- [ ] **Step 3: Implement** with the interfaces above. Use `urllib.parse.urlsplit`; check the raw string for a
  leading `-`, `::` and control characters before parsing.
- [ ] **Step 4: Run** the same command. Expected: all pass, and the existing API tests still pass, because
  `file:///r.git` is a valid URL.
- [ ] **Step 5: Commit** `feat: validate repository URLs and branch names; run branch per work item`.

---

### Task 2: Git command helper and `GitWorkspace` basics

**Files:**
- Create: `app/workspace/gitcmd.py`, `app/workspace/base.py`, `app/workspace/git.py`, `tests/workspace/__init__.py`, `tests/workspace/gitrepo.py` (test helper)
- Test: `tests/workspace/test_git.py`

**Interfaces:**
- Consumes: `validate_repo_url`, `validate_branch_name` (Task 1).
- Produces:
  - `class GitError(Exception)`: its message is `git <subcommand> failed (exit N): <last 2000 chars of stderr>`.
    The message never includes the full argv.
  - `git(args: Sequence[str], *, cwd: Path, home: Path, extra_env: Mapping[str, str] | None = None, check: bool = True, timeout: float = 600) -> subprocess.CompletedProcess[bytes]`.
    It prepends `git -c core.hooksPath=/dev/null` and builds the environment described in Global Constraints
    (`extra_env` is added on top, used only for `GIT_ASKPASS` and its username variable).
  - `@dataclass(frozen=True) ChangedPath`: `status: str` (`A`, `M`, `D`, `T`), `path: str`, `new_mode: str` (e.g.
    `100644`, `120000`, `160000`, `000000` for deleted).
  - `class Workspace(Protocol)` with the methods below. `class GitWorkspace(root: Path, state_dir: Path, *, author_name: str, author_email: str)`
    implements it:
    - `clone(url: str, base_branch: str) -> str`: validates both inputs, then runs
      `clone --no-recurse-submodules --branch <base> -- <url> <root>` and returns the base SHA.
    - `create_branch(name: str) -> None`: validates, then `switch -c <name>`.
    - `head() -> str`.
    - `stage_all() -> None`: `add -A`.
    - `commit_checkpoint(message: str) -> str`: commits staged changes, if any, with the configured identity and
      `--no-verify --no-gpg-sign`. Returns `HEAD`.
    - `reset_to(sha: str) -> None`: `reset --hard <sha>` then `clean -fdx`.
    - `is_ancestor(sha: str) -> bool`: `merge-base --is-ancestor`.
    - `changed_paths(base: str) -> list[ChangedPath]`: parses
      `diff --cached --raw -z --no-renames --no-ext-diff <base>`.
    - `added_text(base: str) -> str`: the `+` lines of `diff --cached -U0 --no-ext-diff --no-color <base>`, without
      the `+++` headers, decoded as UTF-8 with `replace`.
  - `tests/workspace/gitrepo.py`:
    - `make_remote(tmp: Path, files: Mapping[str, str], *, branch: str = "main") -> str` builds a bare repo from
      `files` and returns its `file://` URL.
    - `SAMPLE_FILES` is the Java-shaped tree from design decision 2.

- [ ] **Step 1: Write the failing tests**

```python
def test_clone_and_branch(tmp_path):               # clone(url, "main") returns 40-hex sha == head(); create_branch("agent/wi-1"); `git branch --show-current` == "agent/wi-1"
def test_checkpoint_commits_only_changes(tmp_path):# no change -> commit_checkpoint returns same sha; write file + stage_all -> new sha, author "sdlc-bot <sdlc-bot@localhost>"
def test_reset_to_discards_everything(tmp_path):   # modify tracked, add untracked + ignored file; reset_to(base) -> clean tree, untracked gone
def test_changed_paths_statuses(tmp_path):         # add, modify, delete, chmod +x -> statuses A, M, D and new_mode 100755
def test_added_text(tmp_path):                     # added lines appear, removed lines do not, no "+++ b/" header
def test_hooks_never_run(tmp_path):                # write executable .git/hooks/pre-commit and .githooks/pre-commit (each touches a marker) and `git config core.hooksPath .githooks` inside the clone; commit_checkpoint -> no marker file
def test_global_git_config_is_ignored(tmp_path, monkeypatch):  # HOME=tmp with .gitconfig [commit] gpgsign=true, [alias] commit=!false; commit_checkpoint succeeds
def test_clone_rejects_hostile_url_without_running_git(tmp_path, monkeypatch):  # monkeypatch subprocess.run to fail the test if called; clone("ext::sh -c x", "main") raises InvalidInput
def test_clone_missing_branch_raises_git_error(tmp_path):  # clone(url, "nope") -> GitError mentioning "clone"
```

- [ ] **Step 2: Run** `uv run pytest tests/workspace -q`. Expected: FAIL (`ModuleNotFoundError: app.workspace.git`).
- [ ] **Step 3: Implement** `gitcmd.py`, `base.py` and `git.py`.
- [ ] **Step 4: Run** the same command. Expected: 9 passed.
- [ ] **Step 5: Commit** `feat: git command helper and GitWorkspace`.

---

### Task 3: Diff gate

**Files:**
- Create: `app/gates/base.py`, `app/gates/paths.py`, `app/gates/diff.py`
- Test: `tests/gates/__init__.py`, `tests/gates/test_paths.py`, `tests/gates/test_diff.py`

**Interfaces:**
- Consumes: `Workspace`, `ChangedPath` (Task 2); `tests/workspace/gitrepo.py`.
- Produces:
  - `@dataclass(frozen=True) GateResult`: `gate: str`, `passed: bool`, `summary: str`,
    `findings: tuple[str, ...] = ()`. M3 extends it with report refs and feedback.
  - `paths.py`:
    - `glob_match(path: str, pattern: str) -> bool` (design decision 6).
    - `ALWAYS_PROTECTED: tuple[str, ...]` (design decision 5).
  - `diff.py`: `check_diff(ws: Workspace, base: str, *, allowed: Sequence[str], protected: Sequence[str] = ()) -> GateResult`
    with `gate="diff"`. Each failure adds one finding string:
    - `history rewritten: <base> is not an ancestor of HEAD`. When this happens, it is the only finding.
    - `not allowed: <path>`: no `allowed` pattern matches.
    - `protected: <path>`: matches `protected` or `ALWAYS_PROTECTED`, including deletions.
    - `submodule: <path>` for mode `160000`.
    - `symlink outside repository: <path>` for mode `120000` when the target is absolute or resolves outside the
      repo root. Read the target with `os.readlink`.

    The summary is `"diff ok (<n> paths)"` or `"<k> problem(s)"`.
  - `Workspace` gains `root: Path` (property) so the gate can read symlink targets.

- [ ] **Step 1: Write the failing tests**

```python
# test_paths.py
@pytest.mark.parametrize("path,pattern,ok", [("src/main/java/A.java", "src/main/**", True), ("src/mainx/A.java", "src/main/**", False),
    ("a/b.md", "*.md", False), ("b.md", "*.md", True), ("x/y/z.java", "**/*.java", True), (".sdlc/dummy/plan.md", ".sdlc/**", True),
    ("Jenkinsfile", "Jenkinsfile", True), ("ci/Jenkinsfile", "Jenkinsfile", False)])
def test_glob_match(path, pattern, ok)
# test_diff.py (each test: clone SAMPLE_FILES remote, base = head(), mutate, stage_all, check_diff(allowed=[".sdlc/**", "src/main/**"]))
def test_allowed_change_passes()
def test_forbidden_path_rejected()            # edit src/test/java/AppTest.java -> "not allowed: src/test/java/AppTest.java"
def test_protected_beats_allowed()            # protected=["src/main/resources/**"], edit there -> "protected: ..."
def test_always_protected_files()             # touch .gitmodules, edit .gitattributes, delete Jenkinsfile, add .github/workflows/x.yml -> 4 "protected:" findings even with allowed=["**"]
def test_symlink_outside_rejected()           # src/main/link -> /etc/passwd and -> ../../../../x -> rejected; src/main/ok -> App.java passes
def test_submodule_rejected()                 # `git update-index --add --cacheinfo 160000,<sha>,src/main/sub` -> "submodule: src/main/sub"
def test_history_rewrite_rejected()           # base = commit_checkpoint(...) after a change; then `git commit --amend -m x` -> findings == ["history rewritten: <base> is not an ancestor of HEAD"]
def test_hostile_file_names_are_checked()     # allowed=["src/main/**"]; add "src/main/a b.java", "src/main/-rf", "src/main/é.java" (pass) and "src/test/new\nline.java" (fail) -> exactly one finding, path contains "\n"
```

- [ ] **Step 2: Run** `uv run pytest tests/gates -q`. Expected: FAIL (`ModuleNotFoundError: app.gates.paths`).
- [ ] **Step 3: Implement** with the interfaces above. `glob_match` translates the pattern to a regex: `**` becomes
  `.*`, `*` becomes `[^/]*`, `?` becomes `[^/]`, and everything else is `re.escape`d. Match with `re.fullmatch`.
- [ ] **Step 4: Run** the same command. Expected: all pass.
- [ ] **Step 5: Commit** `feat: diff gate with path allowlist, protected files, symlinks and history check`.

---

### Task 4: Secret scan, squash, pre-push gate, push

**Files:**
- Create: `app/gates/secrets.py`, `app/gates/prepush.py`, `app/workspace/askpass.py`
- Modify: `app/workspace/base.py`, `app/workspace/git.py`
- Test: `tests/gates/test_secrets.py`, `tests/gates/test_prepush.py`, `tests/workspace/test_push.py`

**Interfaces:**
- Consumes: `check_diff`, `GateResult` (Task 3); `GitWorkspace` (Task 2).
- Produces:
  - `secrets.py`:
    - `SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...]`, named patterns:
      - `private-key`: `-----BEGIN [A-Z ]*PRIVATE KEY-----`
      - `aws-access-key`: `AKIA[0-9A-Z]{16}`
      - `github-token`: `gh[pousr]_[A-Za-z0-9]{36,}`
      - `gitlab-token`: `glpat-[A-Za-z0-9_-]{20,}`
      - `anthropic-key`: `sk-ant-[A-Za-z0-9_-]{20,}`
      - `openai-key`: `sk-[A-Za-z0-9]{32,}`
      - `slack-token`: `xox[baprs]-[A-Za-z0-9-]{10,}`
    - `scan_text(text: str, secret_values: Sequence[str]) -> list[str]` returns findings `pattern: <name>` or
      `exact secret value <i>`. It never includes the matched text. Values shorter than 8 characters are ignored.
  - `prepush.py`: `pre_push_gate(ws: Workspace, base: str, *, allowed: Sequence[str], protected: Sequence[str], secret_values: Sequence[str]) -> GateResult`
    with `gate="pre-push"`. It combines `check_diff` against `base` with `scan_text(ws.added_text(base), secret_values)`.
  - `askpass.py`:
    - `write_askpass(state_dir: Path) -> Path` writes `askpass.sh` (mode `0700`). The script prints
      `$SDLC_GIT_USERNAME` when its first argument contains `Username`, and otherwise prints the contents of the
      file named by `$SDLC_GIT_TOKEN_FILE`.
    - The token itself is never in the environment; only the file path is.
  - `Workspace` / `GitWorkspace` additions:
    - `squash(onto: str, message: str) -> str`: `reset --soft <onto>` then commit. Returns the new `HEAD`, whose
      parent is `onto`. If there is nothing to squash, it returns `onto`.
    - `push(url: str, branch: str, *, username: str | None = None, token_file: Path | None = None) -> None`:
      validates URL and branch, then runs `push -- <url> HEAD:refs/heads/<branch>`. The URL is passed as given, with
      no credentials. With a `token_file`, `extra_env` carries `GIT_ASKPASS`, `SDLC_GIT_USERNAME` and
      `SDLC_GIT_TOKEN_FILE`. There is no force push.

- [ ] **Step 1: Write the failing tests**

```python
# test_secrets.py
def test_patterns_found()                         # each pattern name found in a sample line; finding text has no secret
def test_exact_value_found_and_redacted()         # value "s3cr3t-value-123" -> ["exact secret value 0"]; "s3cr3t" not in any finding
def test_short_values_ignored()                   # value "abc" -> []
# test_prepush.py
def test_prepush_passes_clean_change()
def test_prepush_blocks_secret_value()            # added line contains the secret file's value -> passed False, "exact secret value 0"
def test_prepush_blocks_forbidden_path()
# test_push.py
def test_squash_then_push_to_bare_remote(tmp_path)  # 3 checkpoint commits -> squash(base) -> one commit, parent == base; push(url, "agent/wi-1"); remote `rev-parse agent/wi-1` == local head
def test_push_rejects_non_fast_forward(tmp_path)    # remote branch moved independently -> push raises GitError (no force)
def test_push_token_never_leaks(tmp_path)           # spy on gitcmd.git via monkeypatch; push(url, br, username="sdlc-bot", token_file=f) to file:// remote; assert token not in any argv, not in extra_env values, not in .git/config; GIT_ASKPASS script run with "Password for x" prints token, with "Username for x" prints "sdlc-bot"
def test_push_failure_message_has_no_token(tmp_path) # push to file:///missing.git with token_file -> GitError; token not in str(error)
```

- [ ] **Step 2: Run** `uv run pytest tests/gates tests/workspace -q`. Expected: FAIL (`ModuleNotFoundError`).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the same command. Expected: all pass.
- [ ] **Step 5: Commit** `feat: secret scan, pre-push gate, squash and push with askpass`.

---

### Task 5: Pipeline with workspace and checkpoints

**Files:**
- Modify:
  - `app/worker/client.py`: `JobSpec.run_branch: str`.
  - `app/worker/pipeline.py`.
  - `app/launcher/inprocess_client.py`: fill `run_branch`.
  - `app/launcher/inprocess.py`: `worker_fn` built with a workspace factory.
  - `app/api/main.py` and `app/worker/main.py`: wiring.
  - `app/core/settings.py`: `work_dir`, `git_author_name`, `git_author_email`.
  - `tests/test_architecture.py`: extend the bans.
  - `tests/worker/fakes.py`, `tests/worker/test_pipeline.py`.
  - `tests/launcher/helpers.py` and the tests that use it, plus `tests/api/test_e2e.py`: use a real bare remote.
- Create: `app/worker/workspaces.py`
- Test: `tests/worker/test_pipeline_git.py`

**Interfaces:**
- Consumes: Tasks 1–4.
- Produces:
  - `@dataclass(frozen=True) StageContext`: `job: JobSpec`, `stage: Stage`, `client: ControlPlaneClient`, `workspace: Workspace`.
    `StageHandler = Callable[[StageContext], StageReport]`.
  - `dummy_stage(ctx) -> StageReport` logs, writes `.sdlc/dummy/<stage>.md` (content `dummy <stage>\n`), and returns
    passed.
  - `WorkspaceFactory = Callable[[JobSpec], Workspace]`.
  - `app/worker/workspaces.py`: `local_workspace_factory(work_dir: Path, *, author_name: str, author_email: str) -> WorkspaceFactory`.
    It creates `<work_dir>/runs/<run_id>/{repo,state}`. It raises `FileExistsError` if `repo` already exists.
  - `run_worker(run_id, client, *, workspace_factory: WorkspaceFactory, handlers=None, allowlists: Mapping[Stage, Sequence[str]] | None = None, protected: Sequence[str] = ()) -> RunStatus`.
    - **Setup:** get the job, `clone(repository_url, base_branch)`, `create_branch(run_branch)`; the checkpoint is
      `head()`. Any setup exception means `finish_run(FAILED, "workspace setup failed: <ExcType>: <msg>")`.
    - **Per stage:** heartbeat, `stage_started`, the handler (exception becomes a failed report, as in M1). If the
      report passed: `stage_all()`, then `check_diff(ws, checkpoint, allowed=allowlists.get(stage, (".sdlc/**",)), protected=protected)`.
      - If the gate fails: `reset_to(checkpoint)`; the report becomes failed with summary
        `"diff gate: " + "; ".join(findings)`.
      - If it passes: `checkpoint = commit_checkpoint(f"sdlc: {stage} checkpoint (run {run_id})")`, and the report
        carries `checkpoint_sha=checkpoint`.
    - The rest is as in M1 (the first failure means `FAILED`, all passing means `DONE`).
  - Settings: `work_dir: Path = Path.home() / ".cache" / "agentic-sdlc"`, `git_author_name: str = "sdlc-bot"`,
    `git_author_email: str = "sdlc-bot@localhost"`.
  - `InProcessLauncher` and `run_inline` defaults stay `run_worker`. `create_app` and `worker/main.py` pass
    `functools.partial(run_worker, workspace_factory=local_workspace_factory(...))` as `worker_fn`.
  - Architecture test: the ban list applies to `app/worker/` (except `main.py`), `app/workspace/` and `app/gates/`,
    and also bans `app.scm`.

- [ ] **Step 1: Write the failing tests** (`tests/worker/test_pipeline_git.py`, real git, `RecordingClient` whose
  job points at `make_remote(tmp, SAMPLE_FILES)`):

```python
def test_checkpoint_per_stage()                 # DONE; 9 stage_finished reports with 40-hex checkpoint_sha, all distinct; each is the parent of the next (`git rev-parse <sha>^`); first parent is the base sha
def test_forbidden_path_fails_and_resets()      # handler for IMPLEMENT writes src/test/java/Evil.java -> FAILED; summary starts "diff gate: not allowed: src/test/java/Evil.java"; file gone from workspace; HEAD == last good checkpoint
def test_history_rewrite_fails()                # handler for BUILD runs `git commit --amend -m x` on the previous checkpoint -> FAILED, summary contains "history rewritten"
def test_missing_base_branch_fails_cleanly()    # job.base_branch "nope" -> FAILED, finish_run error starts "workspace setup failed: GitError"
def test_workspace_layout(tmp_path)             # local_workspace_factory(tmp) creates runs/<id>/repo and runs/<id>/state; second call for same run raises FileExistsError
```
  Update the M1 tests to the new handler signature (`StageContext`) and to a real bare remote. In
  `tests/launcher/helpers.py`, `queue_run` registers `make_remote(...)`'s URL; the e2e and CLI tests use
  `work_dir=tmp_path`. Also assert in `test_run_goes_to_done_through_dispatcher` that every stage in the API response
  has a 40-hex `checkpoint_sha`.

- [ ] **Step 2: Run** `uv run pytest -q`. Expected: FAIL. The new tests fail on the missing `run_branch`,
  `workspace_factory` and `StageContext`.
- [ ] **Step 3: Implement** with the interfaces above.
- [ ] **Step 4: Run** `uv run pytest -q` and the `-m postgres` command. Expected: all pass.
- [ ] **Step 5: Commit** `feat: pipeline clones, checkpoints every stage and gates the diff`.

---

### Task 6: Gitea `ScmClient` and docs

**Files:**
- Create: `app/scm/base.py`, `app/scm/gitea.py`
- Modify: `app/core/settings.py` (`git_base_url: str = "http://localhost:3000"`, `git_api_token: SecretStr | None = None`), `CLAUDE.md`, `docs/architecture.md` (§11 run branch name, §17 decision log), `.gitignore` (nothing new needed; verify)
- Test: `tests/scm/__init__.py`, `tests/scm/test_gitea.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) PullRequest`: `number: int`, `url: str`.
  - `class ScmError(Exception)`: its message is `"<METHOD> <path> -> <status>"`, with no headers and no token.
  - `class ScmClient(Protocol)`: `create_or_update_pr(repo_url: str, *, head: str, base: str, title: str, body: str) -> PullRequest`.
  - `class GiteaClient(base_url: str, token: SecretStr, *, transport: httpx.BaseTransport | None = None, timeout: float = 10.0)`:
    - Uses the `Authorization: token <token>` header.
    - Parses `owner/repo` from the last two path segments of `repo_url`, dropping `.git`. Raises `ScmError` if there
      are fewer than two.
    - `create_or_update_pr` pages through `GET /api/v1/repos/{owner}/{repo}/pulls?state=open&page=N&limit=50` until a
      page is empty, looking for `head.ref == head and base.ref == base`.
      - If found: `PATCH /api/v1/repos/{owner}/{repo}/pulls/{number}` with `{title, body}`.
      - Otherwise: `POST /api/v1/repos/{owner}/{repo}/pulls` with `{head, base, title, body}`.
    - Returns `PullRequest(number, html_url)`. Any non-2xx response raises `ScmError`.

- [ ] **Step 1: Write the failing tests** (`httpx.MockTransport` recording requests):

```python
def test_creates_pr_when_none_open()      # GET page 1 [] -> POST body {"head": "agent/wi-1", "base": "main", ...}; returns PullRequest(5, url)
def test_updates_existing_pr()            # GET page 1 has matching pr number 3 -> PATCH /pulls/3, no POST
def test_pages_until_empty()              # match on page 2 -> GET page=1, page=2, then PATCH
def test_auth_header_and_owner_repo()     # repo_url "http://localhost:3000/sdlc/spring-sample.git" -> path /api/v1/repos/sdlc/spring-sample/pulls; header "token t0k3n-value"
def test_error_has_no_token()             # POST returns 422 -> ScmError; "t0k3n-value" not in str(err)
def test_bad_repo_url()                   # "http://localhost:3000/onlyone" -> ScmError
```

- [ ] **Step 2: Run** `uv run pytest tests/scm -q`. Expected: FAIL (`ModuleNotFoundError: app.scm.gitea`).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Docs.**
  - `docs/architecture.md`:
    - §11: run branch `agent/wi-<work_item_id>` (one per work item, shared by its jobs).
    - §17: one line each for the run branch, the always-protected generic files, and "no push until the M6
      approval".
  - `CLAUDE.md`: nothing new to run (no new commands); check that the commands list still holds.
- [ ] **Step 6: Lint and commit.** Run `uv run ruff check . && uv run ruff format --check . && uv run mypy app`.
  Expected: clean. Commit `feat: Gitea ScmClient for pull requests`, then `docs: M2 decisions`.
