# Dev setup — local environment with Docker

How to run and test the platform on one Linux machine (personal PC or dev VM) with Docker.
V1 is single-user with no login, so everything listens on `127.0.0.1` only.

Files named here (`dev/compose.yaml`, `.env.example`, settings names) are created in M0; names may change then.
Update this document when they do.

## 1. Requirements

| Item | Minimum | Notes |
|---|---|---|
| CPU / RAM | 4 cores / 12 GB | SonarQube ~2 GB, each Gradle build 1–2 GB |
| Disk | 40 GB free | Docker images, build caches, SonarQube data |
| Docker | Engine + Compose v2 | Your user in the `docker` group |
| `vm.max_map_count` | ≥ 524288 | Needed by SonarQube (Elasticsearch) |
| `uv` | recent | Python 3.12+ is installed by `uv` |
| JDK 21 | Temurin | On the host for `local` workers and the Java tests; `SDLC_JAVA_HOME` if not on `PATH` |
| Network | Maven Central, Gradle | From M3: `repo.maven.apache.org`, `services.gradle.org`, `downloads.gradle.org`, `plugins.gradle.org`, and GitHub release downloads (Gradle distributions redirect there) |
| Git | any recent | |

Checks:
```bash
docker version && docker compose version
sysctl vm.max_map_count          # if lower: sudo sysctl -w vm.max_map_count=524288 (and persist it in /etc/sysctl.d/)
uv --version
java -version                    # after installing the JDK
```

Install JDK 21 for your user only, with SDKMAN:
```bash
curl -s "https://get.sdkman.io" | bash
sdk install java 21-tem          # pick the exact 21.x-tem version that `sdk list java` shows
```
Alternative: run the worker inside the `worker-java` image from the start (more Docker work early, no host JDK).

## 2. Components

```
Host
├─ control plane   uv run sdlc-control-plane (127.0.0.1:8100; UI + API)
├─ worker          per run: a local `sdlc-worker` subprocess (launcher `local`) or a container (`docker`)
└─ docker compose (dev/compose.yaml), all ports bound to 127.0.0.1
    ├─ postgres      :5432   control plane database
    ├─ gitea         :3000   Git host + PR API
    ├─ sonarqube     :9000   local Sonar (Community Build)
    └─ worker-java           one container per run, started by DockerLauncher (M8)
External: LLM provider (API key), package registries (Maven Central, ...)
```

Addresses differ by where the caller runs:

| Service | From the host | From a worker container (M8) |
|---|---|---|
| Postgres | `localhost:5432` | never (the worker has no DB access) |
| Gitea | `http://localhost:3000` | `http://gitea:3000` |
| SonarQube | `http://localhost:9000` | `http://sonarqube:9000` |
| Control plane | `http://localhost:8100` | `http://host.docker.internal:8100` (add `host-gateway` mapping) |

## 3. Planned `dev/compose.yaml` (sketch)

The real file is `dev/compose.yaml`; it pins exact image versions (Postgres 16.16, Gitea 1.27.3,
SonarQube Community Build 26.11) and adds a Postgres healthcheck and a SonarQube logs volume.

```yaml
services:
  postgres:
    image: postgres:16
    environment: { POSTGRES_USER: sdlc, POSTGRES_PASSWORD: sdlc, POSTGRES_DB: sdlc }
    ports: ["127.0.0.1:5432:5432"]
    volumes: [pgdata:/var/lib/postgresql/data]

  gitea:
    image: gitea/gitea:1        # pin a minor version
    environment:
      GITEA__database__DB_TYPE: sqlite3
      GITEA__server__ROOT_URL: http://localhost:3000/
      GITEA__security__INSTALL_LOCK: "true"
    ports: ["127.0.0.1:3000:3000"]
    volumes: [giteadata:/data]

  sonarqube:
    image: sonarqube:community
    ports: ["127.0.0.1:9000:9000"]
    volumes: [sonardata:/opt/sonarqube/data, sonarext:/opt/sonarqube/extensions]

volumes: { pgdata: {}, giteadata: {}, sonardata: {}, sonarext: {} }
```

## 4. One-time setup

### 4.1 Start the services
```bash
docker compose -f dev/compose.yaml up -d --wait   # --wait returns when Postgres is healthy
docker compose -f dev/compose.yaml ps
```

### 4.2 Gitea
Run `uv run python dev/gitea_setup.py` once the services are up. It is safe to run again: it does only what is missing
and prints `nothing to do` when everything exists. It creates:
- the admin `sdlc-admin` (random password, saved to `~/.config/agentic-sdlc/gitea-admin.password`);
- the private org `sdlc` and the private repository `sdlc/spring-sample`, with `samples/spring-sample/` pushed as
  `main`;
- the bot `sdlc-bot` with **write** access to that repository (its password is random and never stored);
- branch protection on `main`: only `sdlc-admin` may push. Runs push only to `agent/*` branches;
- two `write:repository` tokens: `gitea-bot.token` (sdlc-bot; the worker pushes with it) and `gitea-api.token`
  (sdlc-admin; the control plane opens PRs with it).

Every file in `~/.config/agentic-sdlc/` is mode `0600`, and the script never prints a secret. Log in at
`http://localhost:3000` as `sdlc-admin` with the saved password to review and merge PRs.

Real-Gitea test (opt-in): `SDLC_GITEA_TESTS=1 uv run pytest -m gitea`.

### 4.3 SonarQube
1. Open `http://127.0.0.1:9000` and change the `admin` / `admin` password. Keep the new one in a file readable only by
   you (e.g. `~/.config/agentic-sdlc/sonar-admin.password`, `chmod 600`), not in `.env`.
2. Keep **Force user authentication** on. The platform authenticates with a token:
   - simplest: My Account → Security → generate a **Global Analysis Token**. It can scan and read issues, but not
     security hotspots (the gate then logs a warning and lists none for the approval);
   - for hotspots too: create a user `sdlc-bot` with the global permissions *Execute Analysis* and *Create Projects*
     and generate a **User Token** for it.

   Save the token in a file outside the repository (e.g. `~/.config/agentic-sdlc/sonar-analysis.token`,
   `chmod 600`).
3. In `.env`: `SDLC_SONAR_URL=http://127.0.0.1:9000` and `SDLC_SONAR_TOKEN_FILE=<the token file>`. The Sonar stage is
   skipped while `SDLC_SONAR_URL` is empty.
4. Community Build analyses one branch per project. The platform uses one project per target repo
   (`sonar.project_key` in the repo config, default: the repository name) and reads each run's issues right after its
   scan, one scan at a time per repository (architecture §5.1).
5. Quality profile, for parity with CI: if you can export the team's Java profile (Quality Profiles → Back up), restore
   it here and set it as default for Java. Otherwise the server's built-in default applies (26.x: *Sonar way core*,
   about 260 Java rules).
6. Gradle repositories without their own `org.sonarqube` plugin get it from our init script (plugin
   `7.6.0.18749`, from the Gradle Plugin Portal). Maven repositories cannot be scanned yet.
7. Real-server test (a few minutes): `SDLC_JAVA_TESTS=1 SDLC_SONAR_TESTS=1 uv run pytest -m sonar`.

### 4.4 LLM
- Get an API key from your provider and set a **spending limit** on it. V1 has no sandbox: the agent can read this key.
- Save the key in a file outside the repository, readable only by you (`chmod 600`), e.g.
  `~/.config/agentic-sdlc/llm.key`. Never put the key itself in `.env` or an environment variable.
- In `.env`: `SDLC_LLM_MODEL` (a LiteLLM model string, e.g. `anthropic/claude-sonnet-5-5`), `SDLC_LLM_API_KEY_FILE`
  (the key file's path) and, for a gateway, `SDLC_LLM_BASE_URL`.
- **OpenRouter** (one key, many models): `SDLC_LLM_MODEL=openrouter/<vendor>/<model>` as listed on openrouter.ai, e.g.
  `openrouter/deepseek/deepseek-v4.1-flash`; no base URL needed. LiteLLM has no price for the newest models, so set
  `SDLC_LLM_INPUT_COST_PER_MTOK` / `SDLC_LLM_OUTPUT_COST_PER_MTOK` (USD per million tokens, from the model page)
  or the recorded cost stays 0 (tokens are always counted). Network: `openrouter.ai`.
- Agent stages (Plan, Tests, Implement, Review) run only when `SDLC_LLM_MODEL` is set; without it Plan, Tests and
  Implement stay dummies and Review is skipped. Failure triage is opt-in per repository (`optional_gates.triage`).
- The agent's glob and grep tools need ripgrep (`rg`) on the PATH (`sudo apt install ripgrep`).
- Real-LLM test (costs money, a few minutes; needs the Sonar settings too):
  `SDLC_LLM_TESTS=1 SDLC_JAVA_TESTS=1 SDLC_SONAR_TESTS=1 uv run pytest -m llm -s`.

### 4.5 `.env`
Copy `.env.example` to `.env` (git-ignored) and fill it in. Planned variables:
```
SDLC_DATABASE_URL=postgresql+psycopg://sdlc:sdlc@localhost:5432/sdlc
SDLC_GIT_BASE_URL=http://localhost:3000
SDLC_GIT_USERNAME=sdlc-bot
SDLC_GIT_TOKEN_FILE=~/.config/agentic-sdlc/gitea-bot.token      # worker push token file, never the token
SDLC_GIT_API_TOKEN_FILE=~/.config/agentic-sdlc/gitea-api.token  # control plane PR token file
SDLC_APPROVAL_EXPIRY_H=24     # pending human requests park the run after this many hours
SDLC_SONAR_URL=http://127.0.0.1:9000
SDLC_SONAR_EDITION=community   # community | enterprise
SDLC_SONAR_TOKEN_FILE=...     # path to the token file, never the token
SDLC_LLM_MODEL=...
SDLC_LLM_BASE_URL=...
SDLC_LLM_API_KEY_FILE=...     # path to the key file, never the key
SDLC_LOCAL_USER=me            # name recorded in audit (no login in V1)
```
Secrets are never in `.env`: it holds only the paths of the secret files. In the worker container (M8) they are mounted as files under
`/run/secrets/` (architecture §12.2), never passed as environment variables.

## 5. Run

```bash
uv sync
uv run alembic upgrade head
uv run sdlc-control-plane          # or: uv run uvicorn sdlc_control_plane.api.main:app --host 127.0.0.1 --port 8100 --reload
```
Build the UI once (`cd web && npm ci && npx ng build`), then open `http://127.0.0.1:8100`: runs, live logs,
the pending-approvals inbox, approval screens with the Monaco diff, and repository settings. For UI work, run
`cd web && npx ng serve` and open `http://127.0.0.1:4200` (it proxies `/api` to the control plane). Port 8100 avoids 8000, which other local tools often use. Never use `--host 0.0.0.0`: with no login, anyone who reaches the port can start and
approve runs.

Worker workspaces (clones) live in `~/.cache/agentic-sdlc/runs/<run id>/` (`SDLC_WORK_DIR` to change) and are kept
after the run for inspection. Gate logs are in each run's `state/logs/`, feedback files in
`~/.cache/agentic-sdlc/artifacts/<run id>/`, and build caches per repository in `~/.cache/agentic-sdlc/cache/`.
The target repository's `.gitignore` must ignore its build outputs (`build/`, `.gradle/`, `target/`); otherwise the
diff gate fails the run at the first gate.

Workers: each run names its launcher (`launcher` on `POST /api/runs` and on follow-up jobs; the UI has a Worker
field). `local` runs `sdlc-worker --run-id <id> --control-plane <url> --token-file <file>` as a subprocess of the
control plane (`SDLC_LOCAL_WORKER_CMD`, default `sdlc-worker`); its output goes to `<work dir>/logs/run-<id>.log`.
`docker` runs it in the stack's image (§7). `SDLC_LAUNCHER` is the default (`local`), `SDLC_LAUNCHERS` the allowed
ones (`local,docker`). The worker reads only `SDLC_*` settings and secret files: never the database or `.env`.

Approvals from the command line (the UI does the same through the browser): a run with `autonomy_level` `supervised` (the default) waits at the plan, the tests
and before the push. Find what waits, look at it, decide:
```bash
curl -s 'localhost:8100/api/approvals?status=pending'
curl -s localhost:8100/api/runs/1/artifacts/plan.json
curl -s -X POST localhost:8100/api/approvals/1/decision -H 'content-type: application/json' \
  -d '{"decision":"request_changes","reentry_stage":"plan","comment":"split T-1"}'
curl -s -X POST localhost:8100/api/approvals/2/decision -H 'content-type: application/json' -d '{"decision":"approve"}'
```
Each request lists its `options` and, per option, the `allowed_reentry` stages. After the pre-PR approval the worker
pushes `agent/wi-<n>` and the control plane opens the PR on Gitea (`pr_url` on the run). Pending requests park the
run after `SDLC_APPROVAL_EXPIRY_H` hours.

Mailbox and follow-up jobs (M9; the run page has a Mailbox panel and, once a run is `DONE` or `FAILED`, a
Follow-up job form). Messages go to the work item (`work_item_id` on the run); the active run reads them at the next
stage boundary, or the next run of the work item does:
```bash
curl -s -X POST localhost:8100/api/work-items/1/messages -H 'content-type: application/json' \
  -d '{"type":"info","body":"timestamps are UTC"}'
curl -s -X POST localhost:8100/api/work-items/1/messages -H 'content-type: application/json' -d '{"type":"pause"}'
curl -s localhost:8100/api/work-items/1/messages          # status and note of each message
curl -s -X POST localhost:8100/api/work-items/1/jobs -H 'content-type: application/json' \
  -d '{"request_text":"add a farewell endpoint","entry_stage":"plan"}'
curl -s localhost:8100/api/work-items/1                   # jobs and their runs
```
A follow-up continues the pushed branch `agent/wi-<n>` and updates the same PR. Its agents see each earlier job's
request, PR text and review findings.

Prompts are files: `prompts/common/<step>/` (shared) and
`packages/worker-java/src/sdlc_worker_java/prompts/<step>/` (Java), with `profile.yaml`, `system.md`, `task.md` and
`rules/*.md` per step (`plan`, `tests`, `implement`, `review`, `triage`). Add a rule by adding a Markdown file under
`rules/`; a `local` worker uses it at the next run, a `docker` worker after the image is rebuilt. Each agent stage
logs the prompt files it used with their hashes.

Contract files: `packages/contract/openapi.json` (internal worker API) and `packages/contract/schemas/*.json` are
generated; after changing the internal API or a contract type run `uv run python dev/contract_files.py --write`.

## 6. Testing by milestone

| Milestone | What to test | Needs |
|---|---|---|
| M0–M1 | `uv run pytest` (SQLite); DB tests against Postgres | compose `postgres` |
| M2 | clone, checkpoints, diff gate on `samples/spring-sample` | local bare repo as remote (no Gitea yet) |
| M3 | gates on the sample repo: `main` green, a broken branch red with correct `feedback-N.md` (`SDLC_JAVA_TESTS=1 uv run pytest -m java`) | JDK 21, network (§1) |
| M4 | spec → feature implemented on the sample repo, gates green | LLM key |
| M5 | review agent + Sonar gate (no open issues on changed lines) | `sonarqube` |
| M6 | plan approval, change request, push to `agent/*`, PR in Gitea (`SDLC_GITEA_TESTS=1 uv run pytest -m gitea`) | `gitea`, `dev/gitea_setup.py` |
| M7 | the M6 scenario driven from the browser (`cd web && npx ng test --watch=false && npm run e2e`) | Node 22.22+, Chromium from `npx playwright install chromium` |
| M8 | same run with the worker in a container, secrets as files (`SDLC_DOCKER_TESTS=1 SDLC_GITEA_TESTS=1 uv run pytest -m docker`) | Docker, `worker-java` image |
| M9 | follow-up job and mailbox messages on the same PR (`SDLC_GITEA_TESTS=1 uv run pytest -m gitea`) | `gitea`, `dev/gitea_setup.py` |
| A | package rules (`tests/test_architecture.py`), contract files, `local` launcher (Playwright), both images (`SDLC_DOCKER_TESTS=1 uv run pytest -m "docker and not gitea"`) | Docker |

Watch LLM cost from M4 on: the platform records tokens per stage; also check the provider dashboard.

## 7. Worker containers (M8)

```bash
docker build --target worker-java -t agentic-sdlc-worker-java:dev .
SDLC_LAUNCHER=docker uv run sdlc-control-plane
```
- `DockerLauncher` runs on the host and calls the Docker CLI. It never mounts the Docker socket into a worker.
- One container per run, named `sdlc-run-<id>`:
  - your uid and gid, a read-only root, `/tmp` on tmpfs, `--cap-drop ALL`, `no-new-privileges`;
  - limits from `SDLC_WORKER_PIDS`, `SDLC_WORKER_CPUS` and `SDLC_WORKER_MEMORY`.
- **Mounts:**
  - the run's directory (`<work dir>/runs/<id>`), so the workspace stays on the host for inspection;
  - the repository's build cache (`<work dir>/cache/<key>`, shared with `local` runs) and `<work dir>/sonar-locks`;
  - read-only secret files under `/run/secrets/`: the LLM key, the Sonar token, the bot's Git token and the
    run-scoped token for the internal API (`/internal/v1/runs/<id>/...`). The Git API token for PRs stays on the host.
- **Network:** `--network host` (`SDLC_DOCKER_NETWORK`). The worker reaches the control plane on
  `127.0.0.1:8100` (`SDLC_CONTROL_PLANE_URL`), Gitea on `localhost:3000` and Sonar on `127.0.0.1:9000`. That is
  weaker isolation than a dedicated network; it is accepted for the PoC.
- **Deferred (not built in M8):**
  - the egress allowlist proxy;
  - a dedicated worker network;
  - gVisor (`--runtime=runsc`).
- **Check that no secret leaks:**
  - `docker inspect sdlc-run-<id>`: the environment holds only paths such as `SDLC_LLM_API_KEY_FILE=/run/secrets/...`;
  - `docker logs sdlc-run-<id>`;
  - the run's logs in the UI: worker log lines are scanned and secret values replaced with `[redacted]`.

  The end-to-end test checks all of this:
  `SDLC_DOCKER_TESTS=1 SDLC_GITEA_TESTS=1 uv run pytest -m docker -s`.

## 8. Reset

```bash
docker compose -f dev/compose.yaml down          # stop, keep data
docker compose -f dev/compose.yaml down -v       # stop and delete all data (Postgres, Gitea, SonarQube)
```
