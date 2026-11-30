from pathlib import Path

from app.gates.prepush import pre_push_gate
from app.workspace.git import GitWorkspace
from tests.workspace.gitrepo import SAMPLE_FILES, make_remote

SECRET = "tok-0123456789abcdef"


def _cloned(tmp: Path) -> tuple[GitWorkspace, str]:
    url = make_remote(tmp / "remote", SAMPLE_FILES)
    ws = GitWorkspace(tmp / "repo", tmp / "state", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    return ws, ws.clone(url, "main")


def _change(ws: GitWorkspace, rel: str, text: str) -> None:
    (ws.root / rel).parent.mkdir(parents=True, exist_ok=True)
    (ws.root / rel).write_text(text)
    ws.stage_all()


def test_prepush_passes_clean_change(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    _change(ws, "src/main/java/A.java", "class A {}\n")
    result = pre_push_gate(ws, base, allowed=["src/main/**"], protected=[], secret_values=[SECRET])
    assert result.passed
    assert result.gate == "pre-push"


def test_prepush_blocks_secret_value(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    _change(ws, "src/main/java/A.java", f'String t = "{SECRET}";\n')
    result = pre_push_gate(ws, base, allowed=["src/main/**"], protected=[], secret_values=[SECRET])
    assert not result.passed
    assert result.findings == ("exact secret value 0",)
    assert SECRET not in result.summary


def test_prepush_blocks_forbidden_path(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    _change(ws, "src/test/java/T.java", "class T {}\n")
    result = pre_push_gate(ws, base, allowed=["src/main/**"], protected=[], secret_values=[])
    assert result.findings == ("not allowed: src/test/java/T.java",)
