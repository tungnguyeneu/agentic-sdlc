from pathlib import Path

import pytest

from sdlc_contract.states import Stage
from sdlc_worker.gates.paths import matches_any
from sdlc_worker.stacks.registry import get_pack
from sdlc_worker_java.pack import JavaPack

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
    assert "README.md" in implement and "docs/**" in implement  # documentation is part of an implementation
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
    from sdlc_worker_java.pack import JavaPack

    pack = JavaPack()
    assert pack.agent_commands("gradle")[0] == ("./gradlew",)
    assert pack.agent_commands("maven")[0] == ("./mvnw",)
    assert ("git", "diff") in pack.agent_commands("gradle")
    assert ("git", "push") not in pack.agent_commands("gradle")


def test_java_pack_red_and_formatter_settings() -> None:
    import pytest

    from sdlc_worker_java.pack import JavaPack

    pack = JavaPack()
    assert "java.lang.UnsupportedOperationException" in pack.red_failure_types
    assert "org.opentest4j.AssertionFailedError" in pack.red_failure_types
    assert pack.stub_body == 'throw new UnsupportedOperationException("not implemented");'
    assert pack.dependency_files == ("build.gradle", "build.gradle.kts", "pom.xml")
    assert pack.formatter("maven", "spotless") == ("./mvnw", "-B", "-ntp", "spotless:apply")
    assert pack.formatter("gradle", "spotless") == ("./gradlew", "--no-daemon", "--console=plain", "spotlessApply")
    with pytest.raises(ValueError):
        pack.formatter("gradle", "prettier")


def _scan(root: Path, branch: str | None = None) -> tuple[str, ...]:
    scan = PACK.sonar_scan(
        "gradle",
        root,
        host_url="http://127.0.0.1:9000",
        project_key="k",
        token_file=Path("/run/secrets/sonar.token"),
        branch=branch,
    )
    assert scan.gate.reports == ("build/sonar/report-task.txt",)
    assert scan.scan_outputs == (".sonar", ".scannerwork")
    return scan.gate.argv


def test_sonar_scan_forces_host_and_key(tmp_path: Path) -> None:
    (tmp_path / "build.gradle").write_text("sonar { properties { property 'sonar.host.url', 'https://team' } }\n")
    argv = _scan(tmp_path)
    assert argv[:3] == ("./gradlew", "--no-daemon", "--console=plain")
    assert "-Dsonar.host.url=http://127.0.0.1:9000" in argv and "-Dsonar.projectKey=k" in argv
    assert "-Dsonar.coverage.jacoco.xmlReportPaths=build/reports/jacoco/test/jacocoTestReport.xml" in argv
    assert "-PsdlcSonarTokenFile=/run/secrets/sonar.token" in argv
    assert argv[-3:] == ("test", "jacocoTestReport", "sonar")
    init = argv[argv.index("-I") + 1]
    assert Path(init).is_absolute() and Path(init).is_file()


def test_sonar_scan_applies_plugin_only_without_repo_plugin(tmp_path: Path) -> None:
    (tmp_path / "build.gradle").write_text("plugins { id 'java' }\n")
    assert "-PsdlcSonarApply=true" in _scan(tmp_path)
    (tmp_path / "build.gradle").write_text("plugins { id 'org.sonarqube' version '7.6.0.18749' }\n")
    assert "-PsdlcSonarApply=false" in _scan(tmp_path)
    (tmp_path / "build.gradle").unlink()
    (tmp_path / "build.gradle.kts").write_text('plugins { id("org.sonarqube") }\n')
    assert "-PsdlcSonarApply=false" in _scan(tmp_path)


def test_sonar_scan_branch_param(tmp_path: Path) -> None:
    (tmp_path / "build.gradle").write_text("")
    assert "-Dsonar.branch.name=agent/wi-1" in _scan(tmp_path, "agent/wi-1")
    assert not any(a.startswith("-Dsonar.branch.name") for a in _scan(tmp_path))


def test_sonar_scan_maven_not_supported(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not supported for maven"):
        PACK.sonar_scan("maven", tmp_path, host_url="h", project_key="k", token_file=Path("/t"), branch=None)


def test_sonar_init_script_ships() -> None:
    from sdlc_worker_java.pack import SONAR_INIT_SCRIPT

    text = SONAR_INIT_SCRIPT.read_text()
    assert "sonarqube-gradle-plugin:7.6.0.18749" in text
    assert "sdlcSonarTokenFile" in text and "sdlcSonarApply" in text
    assert "withPlugin('org.sonarqube')" in text


def test_sonar_scan_suppression_patterns(tmp_path: Path) -> None:
    import re

    from sdlc_worker.gates.paths import glob_match

    (tmp_path / "build.gradle").write_text("")
    scan = PACK.sonar_scan("gradle", tmp_path, host_url="h", project_key="k", token_file=Path("/t"), branch=None)

    def hit(path: str, line: str) -> bool:
        return any(glob_match(path, glob) and re.search(rx, line) for glob, rx in scan.suppressions)

    java = "src/main/java/com/example/App.java"
    assert hit(java, "int x; // NOSONAR")
    assert hit(java, '@SuppressWarnings("java:S1764")')
    assert hit(java, '@SuppressWarnings({"unchecked", "squid:S00112"})')
    assert hit(java, '@SuppressWarnings("all")')
    assert not hit(java, '@SuppressWarnings("unchecked")')
    assert hit("build.gradle", "sonar { properties { property 'sonar.exclusions', 'src/**' } }")
    assert hit("build.gradle.kts", 'id("org.sonarqube")')
    assert hit("pom.xml", "<sonar.skip>true</sonar.skip>")
    assert not hit("build.gradle", "implementation 'org.example:lib:1.0'")


def test_java_pack_image_name() -> None:
    from sdlc_worker_java.pack import JavaPack

    assert JavaPack().image_name == "agentic-sdlc-worker-java"
