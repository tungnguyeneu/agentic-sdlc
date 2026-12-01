import os
import re
import subprocess
from pathlib import Path

import pytest

from sdlc_contract.validation import InvalidInput
from sdlc_worker.workspace.git import GitWorkspace
from sdlc_worker.workspace.gitcmd import GitError
from tests.worker_core.workspace.gitrepo import SAMPLE_FILES, make_remote, run_git

SHA = re.compile(r"^[0-9a-f]{40}$")


def _ws(tmp: Path) -> GitWorkspace:
    return GitWorkspace(tmp / "repo", tmp / "state", author_name="sdlc-bot", author_email="sdlc-bot@localhost")


def _cloned(tmp: Path) -> tuple[GitWorkspace, str]:
    url = make_remote(tmp / "remote", SAMPLE_FILES)
    ws = _ws(tmp)
    return ws, ws.clone(url, "main")


def test_clone_and_branch(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    assert SHA.match(base)
    assert ws.head() == base
    ws.create_branch("agent/wi-1")
    assert run_git(["branch", "--show-current"], ws.root) == "agent/wi-1"


def test_checkpoint_commits_only_changes(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    ws.stage_all()
    assert ws.commit_checkpoint("nothing") == base
    (ws.root / "new.txt").write_text("x\n")
    ws.stage_all()
    sha = ws.commit_checkpoint("cp")
    assert sha != base
    assert run_git(["log", "-1", "--format=%an <%ae>|%cn", sha], ws.root) == "sdlc-bot <sdlc-bot@localhost>|sdlc-bot"
    assert run_git(["rev-parse", f"{sha}^"], ws.root) == base


def test_reset_to_discards_everything(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    (ws.root / "README.md").write_text("changed\n")
    (ws.root / "untracked.txt").write_text("x\n")
    (ws.root / ".gitignore").write_text("ignored.txt\n")
    (ws.root / "ignored.txt").write_text("x\n")
    ws.reset_to(base)
    assert (ws.root / "README.md").read_text() == "# sample\n"
    assert not (ws.root / "untracked.txt").exists()
    assert not (ws.root / "ignored.txt").exists()
    assert run_git(["status", "--porcelain", "--ignored"], ws.root) == ""


def test_changed_paths_statuses(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    (ws.root / "added.txt").write_text("a\n")
    (ws.root / "README.md").write_text("m\n")
    (ws.root / "Jenkinsfile").unlink()
    os.chmod(ws.root / "build.gradle", 0o755)
    ws.stage_all()
    got = {(c.status, c.path, c.new_mode) for c in ws.changed_paths(base)}
    assert got == {
        ("A", "added.txt", "100644"),
        ("M", "README.md", "100644"),
        ("D", "Jenkinsfile", "000000"),
        ("M", "build.gradle", "100755"),
    }


def test_added_text(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    (ws.root / "README.md").write_text("# sample\nnew line\n")
    (ws.root / "settings.gradle").write_text("")
    ws.stage_all()
    text = ws.added_text(base)
    assert "new line" in text
    assert "rootProject" not in text
    assert "+++" not in text


def test_hooks_never_run(tmp_path: Path) -> None:
    ws, _ = _cloned(tmp_path)
    markers = tmp_path / "markers"
    markers.mkdir()
    (ws.root / ".githooks").mkdir()
    # post-commit and post-checkout are not skipped by --no-verify; only hooksPath=/dev/null stops them.
    for hooks_dir in (ws.root / ".git" / "hooks", ws.root / ".githooks"):
        for name in ("pre-commit", "post-commit", "post-checkout", "reference-transaction"):
            hook = hooks_dir / name
            hook.write_text(f"#!/bin/sh\ntouch {markers}/{hooks_dir.name}-{name}\n")
            hook.chmod(0o755)
    run_git(["config", "core.hooksPath", ".githooks"], ws.root)
    (ws.root / "x.txt").write_text("x\n")
    ws.stage_all()
    sha = ws.commit_checkpoint("cp")
    ws.create_branch("agent/wi-1")
    ws.reset_to(sha)
    assert list(markers.iterdir()) == []


def test_global_git_config_is_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("[commit]\n\tgpgsign = true\n[user]\n\tname = Someone Else\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_AUTHOR_NAME", "env-author")
    ws, base = _cloned(tmp_path)
    (ws.root / "x.txt").write_text("x\n")
    ws.stage_all()
    sha = ws.commit_checkpoint("cp")
    assert sha != base
    assert run_git(["log", "-1", "--format=%an", sha], ws.root) == "sdlc-bot"


def test_clone_rejects_hostile_url_without_running_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("git must not run")

    monkeypatch.setattr(subprocess, "run", boom)
    ws = _ws(tmp_path)
    for url in ("ext::sh -c x", "--upload-pack=touch /tmp/x"):
        with pytest.raises(InvalidInput):
            ws.clone(url, "main")
    with pytest.raises(InvalidInput):
        ws.clone("file:///tmp/r.git", "-x")


def test_clone_missing_branch_raises_git_error(tmp_path: Path) -> None:
    url = make_remote(tmp_path / "remote", SAMPLE_FILES)
    with pytest.raises(GitError, match="clone"):
        _ws(tmp_path).clone(url, "nope")


def test_reset_removes_nested_repository(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    nested = ws.root / "nested"
    nested.mkdir()
    run_git(["init", "-q"], nested)
    ws.reset_to(base)
    assert not nested.exists()


def test_changed_lines(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    (ws.root / "README.md").write_text("# sample\nmore\n")
    app = ws.root / "src/main/java/com/example/App.java"
    app.write_text(app.read_text() + "// one\n// two\n")
    (ws.root / "Jenkinsfile").unlink()
    (ws.root / "odd name\t.txt").write_text("x\n")
    ws.stage_all()
    assert ws.changed_lines(base) == {
        "README.md": {2},
        "src/main/java/com/example/App.java": {4, 5},
        "odd name\t.txt": {1},
    }


def test_changed_lines_include_committed(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    (ws.root / "README.md").write_text("# changed\n")
    ws.stage_all()
    ws.commit_checkpoint("cp")
    assert ws.changed_lines(base) == {"README.md": {1}}


def test_changed_lines_content_that_looks_like_a_header(tmp_path: Path) -> None:
    """An added line `++ i;` shows as `+++ i;` in the diff; it is content, not a file header."""
    ws, _ = _cloned(tmp_path)
    app = ws.root / "src/main/java/com/example/App.java"
    app.write_text("".join(f"line{i}\n" for i in range(1, 9)))
    ws.stage_all()
    base = ws.commit_checkpoint("eight lines")
    lines = app.read_text().splitlines()
    lines[1], lines[6] = "++ i;", "NEW"
    app.write_text("\n".join(lines) + "\n")
    ws.stage_all()
    assert ws.changed_lines(base) == {"src/main/java/com/example/App.java": {2, 7}}


def test_diff_text_against_base(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    (ws.root / "README.md").write_text("# changed\n")
    (ws.root / "NEW.md").write_text("new file\n")
    ws.stage_all()
    ws.commit_checkpoint("c")
    text, truncated = ws.diff_text(base, max_chars=100_000)
    assert "+# changed" in text and "+new file" in text and "NEW.md" in text
    assert truncated is False


def test_diff_text_truncates(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    (ws.root / "BIG.md").write_text("x" * 1000 + "\n")
    ws.stage_all()
    ws.commit_checkpoint("c")
    text, truncated = ws.diff_text(base, max_chars=100)
    assert len(text) <= 100 and truncated is True


def test_read_at(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    assert ws.read_at(base, "README.md", max_bytes=100) == b"# sample\n"
    assert ws.read_at(base, "missing.txt", max_bytes=100) is None
    assert ws.read_at(base, "README.md", max_bytes=3) == b"# sa"  # max_bytes + 1: the caller sees it was cut
    (ws.root / "README.md").write_text("changed\n")
    ws.stage_all()
    ws.commit_checkpoint("c")
    assert ws.read_at("HEAD", "README.md", max_bytes=100) == b"changed\n"
    assert ws.read_at(base, "README.md", max_bytes=100) == b"# sample\n"


def test_read_at_never_loads_a_big_blob(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A huge file is read only up to the cap: the worker must not hold a whole generated blob in memory."""
    import sdlc_worker.workspace.git as git_module

    ws, base = _cloned(tmp_path)
    (ws.root / "big.bin").write_bytes(b"x" * 3_000_000)
    ws.stage_all()
    ws.commit_checkpoint("big")
    seen: list[int] = []
    real = git_module.git

    def spy(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        result = real(args, **kwargs)  # type: ignore[arg-type]
        seen.append(len(result.stdout))
        return result

    monkeypatch.setattr(git_module, "git", spy)
    assert ws.read_at("HEAD", "big.bin", max_bytes=100) == b"x" * 101
    assert max(seen, default=0) < 1000


def test_merge_base(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    ws.create_branch("agent/wi-1")
    (ws.root / "a.txt").write_text("a\n")
    ws.stage_all()
    tip = ws.commit_checkpoint("a")
    assert ws.merge_base(base, tip) == base
    assert ws.merge_base(tip, tip) == tip
