"""changes.json: the full before and after text of each changed file, for the diff review (M7 decision 3)."""

from pathlib import Path

from sdlc_worker.changes import collect_changes
from sdlc_worker.workspace.git import GitWorkspace
from tests.worker_core.workspace.gitrepo import SAMPLE_FILES, make_remote


def _ws(tmp: Path) -> tuple[GitWorkspace, str]:
    url = make_remote(tmp / "remote", SAMPLE_FILES)
    ws = GitWorkspace(tmp / "repo", tmp / "state", author_name="sdlc-bot", author_email="sdlc-bot@localhost")
    return ws, ws.clone(url, "main")


def _commit(ws: GitWorkspace) -> None:
    ws.stage_all()
    ws.commit_checkpoint("change")


def _by_path(changes: dict[str, object]) -> dict[str, dict[str, object]]:
    return {f["path"]: f for f in changes["files"]}  # type: ignore[attr-defined, index]


def test_changes_added_modified_deleted(tmp_path: Path) -> None:
    ws, base = _ws(tmp_path)
    (ws.root / "added.txt").write_text("new\n")
    (ws.root / "README.md").write_text("# sample\nmore\n")
    (ws.root / "Jenkinsfile").unlink()
    _commit(ws)
    changes = collect_changes(ws, base, flagged=())
    assert (changes["base"], changes["head"]) == (base, ws.head())
    files = _by_path(changes)
    assert files["added.txt"] == {
        "path": "added.txt",
        "status": "added",
        "binary": False,
        "truncated": False,
        "flagged": False,
        "original": None,
        "modified": "new\n",
    }
    assert (files["README.md"]["status"], files["README.md"]["original"], files["README.md"]["modified"]) == (
        "modified",
        "# sample\n",
        "# sample\nmore\n",
    )
    assert (files["Jenkinsfile"]["status"], files["Jenkinsfile"]["original"], files["Jenkinsfile"]["modified"]) == (
        "deleted",
        "pipeline {}\n",
        None,
    )


def test_changes_binary_truncated_and_caps(tmp_path: Path) -> None:
    ws, base = _ws(tmp_path)
    (ws.root / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00binary")
    (ws.root / "big.txt").write_text("x" * 300_000)
    (ws.root / "latin.txt").write_bytes("caf\xe9\n".encode("latin-1"))
    for name in ("a", "b", "c"):
        (ws.root / f"{name}.txt").write_text(name * 900_000)
    _commit(ws)
    files = _by_path(collect_changes(ws, base, flagged=(), max_file_chars=1_000_000, max_total_chars=2_000_000))
    assert files["logo.png"]["binary"] is True and files["logo.png"]["modified"] is None
    assert files["latin.txt"]["binary"] is True and files["latin.txt"]["modified"] is None
    assert [files[n]["truncated"] for n in ("a.txt", "b.txt", "c.txt")] == [False, False, True]
    assert files["c.txt"]["modified"] is None
    small = _by_path(collect_changes(ws, base, flagged=()))  # default per-file cap: 200,000
    assert small["big.txt"]["truncated"] is True and small["big.txt"]["modified"] is None
    assert small["a.txt"]["truncated"] is True


def test_changes_flagged_build_files(tmp_path: Path) -> None:
    ws, base = _ws(tmp_path)
    (ws.root / "build.gradle").write_text("plugins { id 'java'; id 'jacoco' }\n")
    (ws.root / "README.md").write_text("x\n")
    _commit(ws)
    files = _by_path(collect_changes(ws, base, flagged=("build.gradle",)))
    assert files["build.gradle"]["flagged"] is True
    assert files["README.md"]["flagged"] is False


def test_changes_json_keeps_utf8() -> None:
    """Escaping non-ASCII (\\uXXXX) would make the artifact up to 6x bigger than the text it holds."""
    from sdlc_worker.changes import changes_json

    doc = {"files": [{"path": "a.txt", "modified": "é" * 10}]}
    raw = changes_json(doc)
    assert "é".encode() in raw and b"\\u00e9" not in raw
