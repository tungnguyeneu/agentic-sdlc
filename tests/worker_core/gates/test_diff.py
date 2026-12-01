import os
from pathlib import Path

from sdlc_worker.gates.diff import check_diff
from sdlc_worker.workspace.git import GitWorkspace
from tests.worker_core.workspace.gitrepo import SAMPLE_FILES, make_remote, run_git

ALLOWED = [".sdlc/**", "src/main/**"]


def _cloned(tmp: Path) -> tuple[GitWorkspace, str]:
    url = make_remote(tmp / "remote", SAMPLE_FILES)
    ws = GitWorkspace(tmp / "repo", tmp / "state", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    return ws, ws.clone(url, "main")


def _write(ws: GitWorkspace, rel: str, text: str = "x\n") -> None:
    path = ws.root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_allowed_change_passes(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    _write(ws, "src/main/java/com/example/New.java")
    _write(ws, ".sdlc/dummy/plan.md")
    ws.stage_all()
    result = check_diff(ws, base, allowed=ALLOWED)
    assert result.passed
    assert result.gate == "diff"
    assert result.summary == "diff ok (2 paths)"
    assert result.findings == ()


def test_forbidden_path_rejected(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    _write(ws, "src/test/java/com/example/AppTest.java", "changed\n")
    ws.stage_all()
    result = check_diff(ws, base, allowed=ALLOWED)
    assert not result.passed
    assert result.findings == ("not allowed: src/test/java/com/example/AppTest.java",)
    assert result.summary == "1 problem(s)"


def test_protected_beats_allowed(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    _write(ws, "src/main/resources/application.properties", "x=1\n")
    ws.stage_all()
    result = check_diff(ws, base, allowed=ALLOWED, protected=["src/main/resources/**"])
    assert result.findings == ("protected: src/main/resources/application.properties",)


def test_always_protected_files(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    _write(ws, ".gitmodules")
    _write(ws, ".gitattributes", "* -text\n")
    (ws.root / "Jenkinsfile").unlink()
    _write(ws, ".github/workflows/x.yml")
    ws.stage_all()
    result = check_diff(ws, base, allowed=["**"])
    assert sorted(result.findings) == [
        "protected: .gitattributes",
        "protected: .github/workflows/x.yml",
        "protected: .gitmodules",
        "protected: Jenkinsfile",
    ]


def test_symlink_outside_rejected(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    main = ws.root / "src" / "main"
    os.symlink("/etc/passwd", main / "abs-link")
    os.symlink("../../../../x", main / "rel-link")
    os.symlink("java/com/example/App.java", main / "ok-link")
    ws.stage_all()
    result = check_diff(ws, base, allowed=ALLOWED)
    assert sorted(result.findings) == [
        "symlink outside repository: src/main/abs-link",
        "symlink outside repository: src/main/rel-link",
    ]


def test_submodule_rejected(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    run_git(["update-index", "--add", "--cacheinfo", f"160000,{base},src/main/sub"], ws.root)
    result = check_diff(ws, base, allowed=ALLOWED)
    assert result.findings == ("submodule: src/main/sub",)


def test_history_rewrite_rejected(tmp_path: Path) -> None:
    ws, _ = _cloned(tmp_path)
    _write(ws, ".sdlc/dummy/plan.md")
    ws.stage_all()
    checkpoint = ws.commit_checkpoint("cp")
    run_git(["commit", "--amend", "-q", "-m", "rewritten"], ws.root)
    ws.stage_all()
    result = check_diff(ws, checkpoint, allowed=ALLOWED)
    assert not result.passed
    assert result.findings == (f"history rewritten: {checkpoint} is not an ancestor of HEAD",)


def test_hostile_file_names_are_checked(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    for name in ("src/main/a b.java", "src/main/-rf", "src/main/é.java", "src/test/new\nline.java"):
        _write(ws, name)
    ws.stage_all()
    result = check_diff(ws, base, allowed=["src/main/**"])
    assert result.findings == ("not allowed: src/test/new\nline.java",)


def test_symlink_chain_escape_rejected(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    main = ws.root / "src" / "main"
    os.symlink("../..", main / "lnk")
    os.symlink("lnk/..", main / "esc")
    ws.stage_all()
    result = check_diff(ws, base, allowed=ALLOWED)
    assert "symlink outside repository: src/main/esc" in result.findings
    assert "symlink outside repository: src/main/lnk" not in result.findings


def test_nested_gitattributes_protected(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    _write(ws, "src/main/.gitattributes", "*.properties -diff\n")
    ws.stage_all()
    result = check_diff(ws, base, allowed=ALLOWED)
    assert result.findings == ("protected: src/main/.gitattributes",)


def test_ignored_and_excluded_files_rejected(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    (ws.root / ".git" / "info").mkdir(exist_ok=True)
    (ws.root / ".git" / "info" / "exclude").write_text("src/test/java/Evil.java\n")
    _write(ws, "src/test/java/Evil.java", "class Evil {}\n")
    _write(ws, "src/main/hidden/.gitignore", "*\n")
    _write(ws, "src/main/hidden/secret.txt", "x\n")
    ws.stage_all()
    result = check_diff(ws, base, allowed=ALLOWED)
    assert not result.passed
    assert "untracked or ignored: src/test/java/Evil.java" in result.findings
    assert "untracked or ignored: src/main/hidden/secret.txt" in result.findings


def test_ignorable_outputs_allowed(tmp_path: Path) -> None:
    ws, base = _cloned(tmp_path)
    _write(ws, ".gitignore", "build/\n")
    _write(ws, "build/classes/App.class", "x")
    ws.stage_all()
    result = check_diff(ws, base, allowed=["**"], ignorable=["build/**"])
    assert result.passed, result.findings
