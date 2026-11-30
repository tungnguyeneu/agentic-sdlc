"""Java / Spring Boot stack pack: Gradle or Maven, JUnit, Checkstyle, JaCoCo."""

from pathlib import Path

from app.core.states import Stage
from app.stacks.base import GateName, GateSpec

BASE_ALLOWED = (".sdlc/**",)

_ALLOWED: dict[Stage, tuple[str, ...]] = {
    Stage.TESTS: ("src/test/**", "src/main/**"),
    Stage.IMPLEMENT: ("src/main/**", "build.gradle", "build.gradle.kts", "pom.xml"),
}

_PROTECTED = (
    "settings.gradle*",
    "gradlew*",
    "gradle/wrapper/**",
    "mvnw*",
    ".mvn/**",
    "config/checkstyle/**",
    "sonar-project.properties",
)

_COMMANDS: dict[str, tuple[str, ...]] = {
    "gradle": ("./gradlew", "--no-daemon", "--console=plain"),
    "maven": ("./mvnw", "-B", "-ntp"),
}

READ_ONLY_GIT: tuple[tuple[str, ...], ...] = (("git", "status"), ("git", "diff"), ("git", "log"), ("git", "show"))

_FORMATTERS: dict[str, dict[str, tuple[str, ...]]] = {
    "spotless": {"gradle": ("spotlessApply",), "maven": ("spotless:apply",)},
}

RED_FAILURE_TYPES = (
    "java.lang.AssertionError",
    "org.opentest4j.AssertionFailedError",
    "org.opentest4j.MultipleFailuresError",
    "java.lang.UnsupportedOperationException",
)

_GATES: dict[str, dict[GateName, tuple[tuple[str, ...], tuple[str, ...]]]] = {
    "gradle": {
        "build": (("test",), ("build/test-results/test/*.xml",)),
        "style": (("checkstyleMain", "checkstyleTest"), ("build/reports/checkstyle/*.xml",)),
        "coverage": (("test", "jacocoTestReport"), ("build/reports/jacoco/test/jacocoTestReport.xml",)),
    },
    "maven": {
        "build": (("test",), ("target/surefire-reports/TEST-*.xml",)),
        "style": (("checkstyle:check",), ("target/checkstyle-result.xml",)),
        "coverage": (("test", "jacoco:report"), ("target/site/jacoco/jacoco.xml",)),
    },
}


class JavaPack:
    def __init__(self, *, timeout_s: float = 1800) -> None:
        self._timeout_s = timeout_s

    @property
    def name(self) -> str:
        return "java"

    @property
    def ignorable(self) -> tuple[str, ...]:
        return ("build/**", ".gradle/**", "target/**")

    @property
    def source_roots(self) -> tuple[str, ...]:
        return ("src/main/java",)

    @property
    def red_failure_types(self) -> tuple[str, ...]:
        return RED_FAILURE_TYPES

    @property
    def stub_body(self) -> str:
        return 'throw new UnsupportedOperationException("not implemented");'

    @property
    def dependency_files(self) -> tuple[str, ...]:
        return ("build.gradle", "build.gradle.kts", "pom.xml")

    def detect(self, root: Path) -> str | None:
        if (root / "build.gradle").is_file() or (root / "build.gradle.kts").is_file():
            return "gradle"
        if (root / "pom.xml").is_file():
            return "maven"
        return None

    def allowlist(self, stage: Stage) -> tuple[str, ...]:
        return BASE_ALLOWED + _ALLOWED.get(stage, ())

    def protected(self, stage: Stage) -> tuple[str, ...]:
        return _PROTECTED + (("src/test/**",) if stage is Stage.IMPLEMENT else ())

    def _check(self, build_tool: str) -> None:
        if build_tool not in _COMMANDS:
            raise ValueError(f"unknown build tool for the java pack: {build_tool}")

    def gate(self, name: GateName, build_tool: str) -> GateSpec:
        self._check(build_tool)
        tasks, reports = _GATES[build_tool][name]
        return GateSpec(argv=_COMMANDS[build_tool] + tasks, reports=reports, timeout_s=self._timeout_s)

    def wrapper(self, build_tool: str) -> str:
        self._check(build_tool)
        return "gradlew" if build_tool == "gradle" else "mvnw"

    def agent_commands(self, build_tool: str) -> tuple[tuple[str, ...], ...]:
        return ((f"./{self.wrapper(build_tool)}",), *READ_ONLY_GIT)

    def formatter(self, build_tool: str, name: str) -> tuple[str, ...]:
        self._check(build_tool)
        if name not in _FORMATTERS:
            raise ValueError(f"unknown formatter for the java pack: {name}")
        return _COMMANDS[build_tool] + _FORMATTERS[name][build_tool]

    def env(self, build_tool: str, cache_dir: Path) -> dict[str, str]:
        self._check(build_tool)
        if build_tool == "gradle":
            return {"GRADLE_USER_HOME": str(cache_dir / "gradle")}
        m2 = cache_dir / "m2"
        return {"MAVEN_USER_HOME": str(m2), "MAVEN_OPTS": f"-Dmaven.repo.local={m2 / 'repository'}"}
