import pytest

from sdlc_worker.gates.paths import ALWAYS_PROTECTED, glob_match


@pytest.mark.parametrize(
    ("path", "pattern", "ok"),
    [
        ("src/main/java/A.java", "src/main/**", True),
        ("src/mainx/A.java", "src/main/**", False),
        ("a/b.md", "*.md", False),
        ("b.md", "*.md", True),
        ("x/y/z.java", "**/*.java", True),
        (".sdlc/dummy/plan.md", ".sdlc/**", True),
        ("Jenkinsfile", "Jenkinsfile", True),
        ("ci/Jenkinsfile", "Jenkinsfile", False),
        ("a.txt", "?.txt", True),
        ("ab/c.txt", "a?c.txt", False),
        ("src/main/A+B.java", "src/main/A+B.java", True),
    ],
)
def test_glob_match(path: str, pattern: str, ok: bool) -> None:
    assert glob_match(path, pattern) is ok


def test_always_protected_list() -> None:
    assert ".gitmodules" in ALWAYS_PROTECTED
    assert ".github/**" in ALWAYS_PROTECTED
    assert ".sdlc/config.yaml" in ALWAYS_PROTECTED
