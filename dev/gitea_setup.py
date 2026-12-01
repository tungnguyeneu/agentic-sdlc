"""Set up the dev Gitea for agentic-sdlc (docs/dev-setup.md §4.2). Safe to run again: it does only what is missing.

Creates the admin `sdlc-admin`, the org `sdlc`, the private repository `sdlc/spring-sample` (with
`samples/spring-sample` pushed as `main`), the bot `sdlc-bot` with write access, branch protection on `main` (only
`sdlc-admin` may push) and two `write:repository` tokens. Every secret goes to a 0600 file in
`~/.config/agentic-sdlc/`; the script prints only step names, paths and URLs.

Run: `uv run python dev/gitea_setup.py` (needs `docker compose -f dev/compose.yaml up -d`).
"""

import io
import os
import re
import secrets
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass, fields
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = Path.home() / ".config" / "agentic-sdlc"
ADMIN_PASSWORD_FILE = CONFIG_DIR / "gitea-admin.password"
BOT_TOKEN_FILE = CONFIG_DIR / "gitea-bot.token"
API_TOKEN_FILE = CONFIG_DIR / "gitea-api.token"
ADMIN = "sdlc-admin"
BOT = "sdlc-bot"
ORG = "sdlc"
REPO = "spring-sample"
SAMPLE = "samples/spring-sample"
BOT_TOKEN_NAME = "agentic-sdlc-push"
API_TOKEN_NAME = "agentic-sdlc-pr"
COMPOSE = ["docker", "compose", "-f", str(ROOT / "dev" / "compose.yaml")]


@dataclass(frozen=True)
class GiteaState:
    admin: bool  # the admin user exists and its password file is on disk
    org: bool
    repo: bool
    repo_has_main: bool
    bot: bool
    collaborator: bool
    protection: bool
    bot_token_file: bool
    api_token_file: bool


STEPS: tuple[tuple[str, str], ...] = (
    ("admin", "admin"),
    ("org", "org"),
    ("repo", "repo"),
    ("push_sample", "repo_has_main"),
    ("bot", "bot"),
    ("collaborator", "collaborator"),
    ("protection", "protection"),
    ("bot_token", "bot_token_file"),
    ("api_token", "api_token_file"),
)
assert [s[1] for s in STEPS] == [f.name for f in fields(GiteaState)]


def plan_actions(state: GiteaState) -> list[str]:
    """The steps still to do, in order."""
    return [step for step, flag in STEPS if not getattr(state, flag)]


def _write_secret(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(value + "\n")
    path.chmod(0o600)


def _read_secret(path: Path) -> str:
    return path.read_text().strip()


def _has_file(path: Path) -> bool:
    return path.is_file() and bool(path.read_text().strip())


def _exists(http: httpx.Client, path: str) -> bool:
    response = http.get(path)
    if response.status_code in (200, 204):
        return True
    if response.status_code == 404:
        return False
    raise SystemExit(f"GET {path} -> {response.status_code}")


def _check(response: httpx.Response, what: str) -> httpx.Response:
    if not response.is_success:
        raise SystemExit(f"{what} -> {response.status_code}")  # never the body: it may echo a secret
    return response


def read_state(base_url: str) -> GiteaState:
    with httpx.Client(base_url=base_url, timeout=10) as anon:
        admin_user = _exists(anon, f"/api/v1/users/{ADMIN}")
    if admin_user and not _has_file(ADMIN_PASSWORD_FILE):
        raise SystemExit(f"user {ADMIN} exists but {ADMIN_PASSWORD_FILE} is missing: restore it or delete the user")
    token_files = {"bot_token_file": _has_file(BOT_TOKEN_FILE), "api_token_file": _has_file(API_TOKEN_FILE)}
    if not admin_user:
        return GiteaState(False, False, False, False, False, False, False, **token_files)
    repo = f"/api/v1/repos/{ORG}/{REPO}"
    with _admin_client(base_url) as http:
        has_repo = _exists(http, repo)
        bot = _exists(http, f"/api/v1/users/{BOT}")
        return GiteaState(
            admin=True,
            org=_exists(http, f"/api/v1/orgs/{ORG}"),
            repo=has_repo,
            repo_has_main=has_repo and _exists(http, f"{repo}/branches/main"),
            bot=bot,
            collaborator=has_repo and bot and _exists(http, f"{repo}/collaborators/{BOT}"),
            protection=has_repo and _exists(http, f"{repo}/branch_protections/main"),
            **token_files,
        )


def _admin_client(base_url: str) -> httpx.Client:
    return httpx.Client(base_url=base_url, auth=(ADMIN, _read_secret(ADMIN_PASSWORD_FILE)), timeout=30)


def create_admin() -> None:
    result = subprocess.run(
        [
            *COMPOSE,
            "exec",
            "-T",
            "-u",
            "git",
            "gitea",
            "gitea",
            "admin",
            "user",
            "create",
            "--admin",
            "--username",
            ADMIN,
            "--email",
            f"{ADMIN}@noreply.localhost",
            "--random-password",
            "--must-change-password=false",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    match = re.search(r"generated random password is '([^']+)'", result.stdout)
    if result.returncode != 0 or match is None:
        raise SystemExit(f"gitea admin user create failed (exit {result.returncode})")  # output may hold the password
    _write_secret(ADMIN_PASSWORD_FILE, match.group(1))


def push_env(state: Path) -> dict[str, str]:
    """Git's environment for the sample push: no user or system git config (a credential helper there would store
    the password askpass hands over), HOME in a throwaway directory, the admin password read from its file."""
    from sdlc_worker.workspace.askpass import write_askpass
    from sdlc_worker.workspace.gitcmd import git_env

    return git_env(
        state,
        {
            "GIT_ASKPASS": str(write_askpass(state)),
            "SDLC_GIT_USERNAME": ADMIN,
            "SDLC_GIT_TOKEN_FILE": str(ADMIN_PASSWORD_FILE),
        },
    )


def push_sample(base_url: str) -> None:
    archive = subprocess.run(["git", "archive", "HEAD", SAMPLE], cwd=ROOT, capture_output=True, check=True).stdout
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "repo"
        state = Path(tmp) / "state"
        state.mkdir()
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(Path(tmp) / "src", filter="data")
        (Path(tmp) / "src" / SAMPLE).rename(work)
        env = push_env(state)

        def git(*args: str) -> None:
            subprocess.run(
                ["git", "-c", "core.hooksPath=/dev/null", *args], cwd=work, env=env, check=True, capture_output=True
            )

        git("init", "--quiet", "-b", "main")
        git("add", "-A")
        git("-c", f"user.name={ADMIN}", "-c", f"user.email={ADMIN}@localhost", "commit", "--quiet", "-m", "sample")
        git("push", "--quiet", "--", f"{base_url}/{ORG}/{REPO}.git", "HEAD:refs/heads/main")


def _create_token(base_url: str, user: str, password: str, name: str, target: Path) -> None:
    with httpx.Client(base_url=base_url, auth=(user, password), timeout=30) as http:
        http.delete(f"/api/v1/users/{user}/tokens/{name}")  # a token whose file was lost is replaced
        created = _check(
            http.post(f"/api/v1/users/{user}/tokens", json={"name": name, "scopes": ["write:repository"]}),
            f"create token {name}",
        )
    _write_secret(target, str(created.json()["sha1"]))


def run_step(step: str, base_url: str) -> None:
    if step == "admin":
        create_admin()
        return
    if step == "push_sample":
        push_sample(base_url)
        return
    if step == "api_token":
        _create_token(base_url, ADMIN, _read_secret(ADMIN_PASSWORD_FILE), API_TOKEN_NAME, API_TOKEN_FILE)
        return
    repo = f"/api/v1/repos/{ORG}/{REPO}"
    with _admin_client(base_url) as http:
        if step == "org":
            _check(http.post("/api/v1/orgs", json={"username": ORG, "visibility": "private"}), "create org")
        elif step == "repo":
            body = {"name": REPO, "private": True, "default_branch": "main", "auto_init": False}
            _check(http.post(f"/api/v1/orgs/{ORG}/repos", json=body), "create repo")
        elif step == "bot":
            body = {
                "username": BOT,
                "email": f"{BOT}@noreply.localhost",
                "password": secrets.token_urlsafe(24),
                "must_change_password": False,
            }
            _check(http.post("/api/v1/admin/users", json=body), "create bot")
        elif step == "collaborator":
            _check(http.put(f"{repo}/collaborators/{BOT}", json={"permission": "write"}), "add collaborator")
        elif step == "protection":
            body = {
                "rule_name": "main",
                "enable_push": True,
                "enable_push_whitelist": True,
                "push_whitelist_usernames": [ADMIN],
            }
            _check(http.post(f"{repo}/branch_protections", json=body), "protect main")
        elif step == "bot_token":
            # The bot's password is never stored: set a fresh one, use it once to create the token, forget it.
            password = secrets.token_urlsafe(24)
            body = {"login_name": BOT, "source_id": 0, "password": password, "must_change_password": False}
            _check(http.patch(f"/api/v1/admin/users/{BOT}", json=body), "set bot password")
            _create_token(base_url, BOT, password, BOT_TOKEN_NAME, BOT_TOKEN_FILE)
        else:
            raise SystemExit(f"unknown step {step}")


def main() -> int:
    sys.path.insert(0, str(ROOT))
    base_url = os.environ.get("SDLC_GIT_BASE_URL", "http://localhost:3000").rstrip("/")
    steps = plan_actions(read_state(base_url))
    if not steps:
        print("nothing to do")
        return 0
    for step in steps:
        print(f"{step} ...", flush=True)
        run_step(step, base_url)
    print(f"done: {base_url}/{ORG}/{REPO}")
    print(f"secrets in {CONFIG_DIR}: {ADMIN_PASSWORD_FILE.name}, {BOT_TOKEN_FILE.name}, {API_TOKEN_FILE.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
