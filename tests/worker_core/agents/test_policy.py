from pathlib import Path

import pytest

from sdlc_worker.agents.policy import CommandPolicy, PathPolicy


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "src" / "main").mkdir(parents=True)
    (root / ".git").mkdir()
    (root / "README.md").write_text("x")
    return root


def test_path_policy_allows_inside_allowlist(repo: Path) -> None:
    policy = PathPolicy(repo, writable=["src/main/**"], protected=[])
    assert policy.check_write("src/main/A.java") is None
    assert policy.check_write(str(repo / "src" / "main" / "A.java")) is None
    assert policy.check_read("README.md") is None
    assert policy.check_read(str(repo)) is None


def test_path_policy_escapes(repo: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "secret.txt").write_text("s")
    (repo / "src" / "main" / "link").symlink_to(elsewhere)
    policy = PathPolicy(repo, writable=["**"], protected=[])
    for path in ("../x", "/etc/passwd", f"{repo}/../x", "src/main/link/secret.txt"):
        reason = policy.check_read(path)
        assert reason is not None and reason.startswith("outside repository"), path
        assert policy.check_write(path) is not None, path
    assert policy.check_write("src/main/link") is not None
    assert policy.check_write(".git/config") == "protected: .git/config"
    assert policy.check_write(".git") == "protected: .git"


def test_symlink_inside_repo_is_not_writable(repo: Path) -> None:
    (repo / "src" / "main" / "real.txt").write_text("r")
    (repo / "src" / "main" / "alias.txt").symlink_to(repo / "src" / "main" / "real.txt")
    policy = PathPolicy(repo, writable=["src/main/**"], protected=[])
    assert policy.check_write("src/main/alias.txt") == "symlink: src/main/alias.txt"
    assert policy.check_read("src/main/alias.txt") is None


def test_path_policy_protected_and_not_allowed(repo: Path) -> None:
    policy = PathPolicy(repo, writable=["**"], protected=["gradlew*"])
    assert policy.check_write("gradlew") == "protected: gradlew"
    assert policy.check_write(".gitmodules") == "protected: .gitmodules"
    narrow = PathPolicy(repo, writable=[".sdlc/**"], protected=[])
    assert narrow.check_write("README.md") == "not allowed in this stage: README.md"
    assert narrow.check_write(".sdlc/plan.json") is None


def test_path_policy_new_file_in_new_dir(repo: Path) -> None:
    policy = PathPolicy(repo, writable=["src/main/**"], protected=[])
    assert policy.check_write("src/main/java/x/New.java") is None


def test_command_policy() -> None:
    policy = CommandPolicy([("./gradlew",), ("git", "status")])
    assert policy.check(["./gradlew", "test"]) is None
    assert policy.check(["git", "status", "-s"]) is None
    assert policy.check(["git", "push"]) == "command not allowed: git push"
    assert policy.check(["git", "status", "--output=/tmp/x"]) == "argument not allowed: --output=/tmp/x"
    assert policy.check(["./gradlew", "--init-script", "x.gradle"]) == "argument not allowed: --init-script"
    assert policy.check([]) == "empty command"
    assert policy.check(["sh", "-c", "x"]) == "command not allowed: sh -c"
    assert policy.check(["git"]) == "command not allowed: git"
