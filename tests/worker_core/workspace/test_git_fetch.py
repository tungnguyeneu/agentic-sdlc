from pathlib import Path

from sdlc_worker.workspace.git import GitWorkspace
from tests.worker_core.workspace.gitrepo import SAMPLE_FILES, make_remote, run_git


def test_fetch_and_fast_forward(tmp_path: Path) -> None:
    url = make_remote(tmp_path / "remote", SAMPLE_FILES)
    ws = GitWorkspace(tmp_path / "repo", tmp_path / "state", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    ws.clone(url, "main")
    ws.create_branch("agent/wi-1")
    ws.push(url, "agent/wi-1")
    other = tmp_path / "human"
    run_git(["clone", "-q", "--branch", "agent/wi-1", url, str(other)], tmp_path)
    (other / "fix.txt").write_text("fixed by hand\n")
    run_git(["add", "-A"], other)
    run_git(["-c", "user.name=h", "-c", "user.email=h@x", "commit", "-q", "-m", "manual fix"], other)
    run_git(["push", "-q", "origin", "agent/wi-1"], other)
    expected = run_git(["rev-parse", "HEAD"], other)
    assert ws.fetch(url, "agent/wi-1") == expected
    assert ws.head() != expected
    ws.fast_forward(expected)
    assert ws.head() == expected
    assert (ws.root / "fix.txt").read_text() == "fixed by hand\n"
