import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

import sdlc_worker.workspace.git as git_module
from sdlc_worker.workspace.askpass import write_askpass
from sdlc_worker.workspace.git import GitWorkspace
from sdlc_worker.workspace.gitcmd import GitError
from tests.worker_core.workspace.gitrepo import SAMPLE_FILES, make_remote, run_git

TOKEN = "t0k3n-ABCDEF-0123456789"


def _cloned(tmp: Path) -> tuple[GitWorkspace, str, str]:
    url = make_remote(tmp / "remote", SAMPLE_FILES)
    ws = GitWorkspace(tmp / "repo", tmp / "state", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    base = ws.clone(url, "main")
    ws.create_branch("agent/wi-1")
    return ws, base, url


def _commit(ws: GitWorkspace, name: str) -> str:
    (ws.root / name).write_text(name)
    ws.stage_all()
    return ws.commit_checkpoint(name)


def test_squash_then_push_to_bare_remote(tmp_path: Path) -> None:
    ws, base, url = _cloned(tmp_path)
    for name in ("a", "b", "c"):
        _commit(ws, name)
    head = ws.squash(base, "feat: squashed")
    assert run_git(["rev-parse", f"{head}^"], ws.root) == base
    assert run_git(["rev-list", "--count", f"{base}..{head}"], ws.root) == "1"
    ws.push(url, "agent/wi-1")
    remote = url.removeprefix("file://")
    assert run_git(["--git-dir", remote, "rev-parse", "agent/wi-1"], tmp_path) == head


def test_squash_nothing_returns_onto(tmp_path: Path) -> None:
    ws, base, _ = _cloned(tmp_path)
    assert ws.squash(base, "noop") == base


def test_push_rejects_non_fast_forward(tmp_path: Path) -> None:
    ws, base, url = _cloned(tmp_path)
    _commit(ws, "a")
    ws.push(url, "agent/wi-1")
    ws.reset_to(base)
    _commit(ws, "b")
    with pytest.raises(GitError, match="push"):
        ws.push(url, "agent/wi-1")


def test_push_token_never_leaks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws, _, url = _cloned(tmp_path)
    _commit(ws, "a")
    token_file = tmp_path / "secrets" / "git-token"
    token_file.parent.mkdir()
    token_file.write_text(TOKEN + "\n")
    calls: list[tuple[Sequence[str], Mapping[str, str] | None]] = []
    real = git_module.git

    def spy(args: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append((list(args), kwargs.get("extra_env")))
        return real(args, **kwargs)

    monkeypatch.setattr(git_module, "git", spy)
    ws.push(url, "agent/wi-1", username="sdlc-bot", token_file=token_file)

    push_calls = [(a, e) for a, e in calls if "push" in a]
    assert push_calls
    for args, env in push_calls:
        assert all(TOKEN not in a for a in args)
        assert env is not None
        assert all(TOKEN not in v for v in env.values())
        askpass = Path(env["GIT_ASKPASS"])
    assert TOKEN not in (ws.root / ".git" / "config").read_text()
    run_env = {"SDLC_GIT_USERNAME": env["SDLC_GIT_USERNAME"], "SDLC_GIT_TOKEN_FILE": env["SDLC_GIT_TOKEN_FILE"]}
    password = subprocess.run([str(askpass), "Password for 'http://x'"], env=run_env, capture_output=True, text=True)
    user = subprocess.run([str(askpass), "Username for 'http://x'"], env=run_env, capture_output=True, text=True)
    assert password.stdout.strip() == TOKEN
    assert user.stdout.strip() == "sdlc-bot"
    assert askpass.stat().st_mode & 0o777 == 0o700


def test_push_failure_message_has_no_token(tmp_path: Path) -> None:
    ws, _, _ = _cloned(tmp_path)
    token_file = tmp_path / "git-token"
    token_file.write_text(TOKEN)
    with pytest.raises(GitError) as err:
        ws.push(f"file://{tmp_path}/missing.git", "agent/wi-1", username="sdlc-bot", token_file=token_file)
    assert TOKEN not in str(err.value)


def test_write_askpass_location(tmp_path: Path) -> None:
    script = write_askpass(tmp_path)
    assert script == tmp_path / "askpass.sh"
    assert script.read_text().startswith("#!/bin/sh")


def test_clone_and_fetch_use_askpass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A private repository is cloned and fetched with the token from a file, never in the URL or the git config."""
    url = make_remote(tmp_path / "remote", SAMPLE_FILES)
    token_file = tmp_path / "secrets" / "git-token"
    token_file.parent.mkdir()
    token_file.write_text(TOKEN + "\n")
    calls: list[tuple[Sequence[str], Mapping[str, str] | None]] = []
    real = git_module.git

    def spy(args: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append((list(args), kwargs.get("extra_env")))
        return real(args, **kwargs)

    monkeypatch.setattr(git_module, "git", spy)
    ws = GitWorkspace(tmp_path / "repo", tmp_path / "state", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    ws.clone(url, "main", username="sdlc-bot", token_file=token_file)
    ws.fetch(url, "main", username="sdlc-bot", token_file=token_file)
    for verb in ("clone", "fetch"):
        (args, env), *_ = [(a, e) for a, e in calls if verb in a]
        assert env is not None and env["SDLC_GIT_TOKEN_FILE"] == str(token_file)
        assert all(TOKEN not in a for a in args)
    assert TOKEN not in (ws.root / ".git" / "config").read_text()
