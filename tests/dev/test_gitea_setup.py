"""The Gitea dev setup script decides its steps from the server's state, so it can run again."""

import dataclasses
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "dev" / "gitea_setup.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("gitea_setup", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["gitea_setup"] = module
    spec.loader.exec_module(module)
    return module


ALL = ["admin", "org", "repo", "push_sample", "bot", "collaborator", "protection", "bot_token", "api_token"]


def test_plan_actions_idempotent() -> None:
    m = _load()
    fields = [f.name for f in dataclasses.fields(m.GiteaState)]
    nothing = m.GiteaState(**dict.fromkeys(fields, False))
    everything = m.GiteaState(**dict.fromkeys(fields, True))
    assert m.plan_actions(nothing) == ALL
    assert m.plan_actions(everything) == []
    empty_repo = dataclasses.replace(everything, repo_has_main=False)
    assert "push_sample" in m.plan_actions(empty_repo)
    tokens_on_disk = dataclasses.replace(nothing, bot_token_file=True, api_token_file=True)
    assert not {"bot_token", "api_token"} & set(m.plan_actions(tokens_on_disk))


def test_push_env_ignores_user_git_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A user credential helper must never see (and store) the admin password the askpass script hands to git."""
    m = _load()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "user.gitconfig"))
    env = m.push_env(tmp_path / "state")
    assert env["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["HOME"] == str(tmp_path / "state")
    assert env["SDLC_GIT_TOKEN_FILE"] == str(m.ADMIN_PASSWORD_FILE)
    assert Path(env["GIT_ASKPASS"]).parent == tmp_path / "state"
