from pathlib import Path

import pytest

from app.core.states import Stage
from app.gates.paths import matches_any
from app.stacks.java import JavaPack
from app.stacks.registry import get_pack

PACK = JavaPack()


@pytest.mark.parametrize(
    ("files", "expected"),
    [(["build.gradle"], "gradle"), (["build.gradle.kts"], "gradle"), (["pom.xml"], "maven"), ([], None)],
)
def test_detect(tmp_path: Path, files: list[str], expected: str | None) -> None:
    for name in files:
        (tmp_path / name).write_text("")
    assert PACK.detect(tmp_path) == expected


def test_allowlists() -> None:
    implement = PACK.allowlist(Stage.IMPLEMENT)
    assert "src/main/**" in implement and "build.gradle" in implement and "src/test/**" not in implement
    assert "src/test/**" in PACK.allowlist(Stage.TESTS)
    assert PACK.allowlist(Stage.BUILD) == (".sdlc/**",)
    assert PACK.allowlist(Stage.PLAN) == (".sdlc/**",)


def test_protected() -> None:
    implement = PACK.protected(Stage.IMPLEMENT)
    assert "src/test/**" in implement and "gradlew*" in implement
    assert "src/test/**" not in PACK.protected(Stage.TESTS)
    for path in (
        "gradlew",
        "gradlew.bat",
        "gradle/wrapper/gradle-wrapper.jar",
        "settings.gradle.kts",
        "mvnw",
        ".mvn/x",
    ):
        assert matches_any(path, PACK.protected(Stage.TESTS)), path


def test_ignorable() -> None:
    assert set(PACK.ignorable) == {"build/**", ".gradle/**", "target/**"}
    assert PACK.source_roots == ("src/main/java",)


def test_gradle_gate_specs() -> None:
    style = PACK.gate("style", "gradle")
    assert style.argv == ("./gradlew", "--no-daemon", "--console=plain", "checkstyleMain", "checkstyleTest")
    assert style.reports == ("build/reports/checkstyle/*.xml",)
    assert PACK.gate("build", "gradle").argv[-1] == "test"
    assert PACK.gate("build", "gradle").reports == ("build/test-results/test/*.xml",)
    assert PACK.gate("coverage", "gradle").reports == ("build/reports/jacoco/test/jacocoTestReport.xml",)
    assert PACK.gate("coverage", "gradle").timeout_s == 1800
    assert PACK.wrapper("gradle") == "gradlew"


def test_maven_gate_specs() -> None:
    assert PACK.gate("coverage", "maven").argv == ("./mvnw", "-B", "-ntp", "test", "jacoco:report")
    assert PACK.gate("coverage", "maven").reports == ("target/site/jacoco/jacoco.xml",)
    assert PACK.gate("build", "maven").reports == ("target/surefire-reports/TEST-*.xml",)
    assert PACK.gate("style", "maven").argv[-1] == "checkstyle:check"
    assert PACK.gate("style", "maven").reports == ("target/checkstyle-result.xml",)
    assert PACK.wrapper("maven") == "mvnw"


def test_timeout_from_constructor() -> None:
    assert JavaPack(timeout_s=60).gate("build", "gradle").timeout_s == 60


def test_env_per_repo_cache(tmp_path: Path) -> None:
    assert PACK.env("gradle", tmp_path / "c") == {"GRADLE_USER_HOME": str(tmp_path / "c" / "gradle")}
    assert PACK.env("maven", tmp_path / "c") == {
        "MAVEN_USER_HOME": str(tmp_path / "c" / "m2"),
        "MAVEN_OPTS": f"-Dmaven.repo.local={tmp_path / 'c' / 'm2' / 'repository'}",
    }


def test_unknown_build_tool() -> None:
    with pytest.raises(ValueError, match="ant"):
        PACK.gate("build", "ant")


def test_registry() -> None:
    assert get_pack("java").name == "java"
    with pytest.raises(KeyError):
        get_pack("cobol")


def test_java_pack_agent_commands() -> None:
    from app.stacks.java import JavaPack

    pack = JavaPack()
    assert pack.agent_commands("gradle")[0] == ("./gradlew",)
    assert pack.agent_commands("maven")[0] == ("./mvnw",)
    assert ("git", "diff") in pack.agent_commands("gradle")
    assert ("git", "push") not in pack.agent_commands("gradle")


def test_java_pack_red_and_formatter_settings() -> None:
    import pytest

    from app.stacks.java import JavaPack

    pack = JavaPack()
    assert "java.lang.UnsupportedOperationException" in pack.red_failure_types
    assert "org.opentest4j.AssertionFailedError" in pack.red_failure_types
    assert pack.stub_body == 'throw new UnsupportedOperationException("not implemented");'
    assert pack.dependency_files == ("build.gradle", "build.gradle.kts", "pom.xml")
    assert pack.formatter("maven", "spotless") == ("./mvnw", "-B", "-ntp", "spotless:apply")
    assert pack.formatter("gradle", "spotless") == ("./gradlew", "--no-daemon", "--console=plain", "spotlessApply")
    with pytest.raises(ValueError):
        pack.formatter("gradle", "prettier")
