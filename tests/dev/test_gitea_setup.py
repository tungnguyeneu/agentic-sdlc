"""The Gitea dev setup script decides its steps from the server's state, so it can run again."""

import dataclasses
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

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
