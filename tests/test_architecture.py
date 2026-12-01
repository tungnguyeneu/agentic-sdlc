"""The package boundaries (docs/architecture.md §3.1, CLAUDE.md rule 1): the control plane and the workers share only
the contract. Checked on the import statements of every source file and on each package's declared dependencies."""

import ast
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ROOT / "packages"
OURS = {"sdlc_contract", "sdlc_control_plane", "sdlc_worker", "sdlc_worker_java", "app", "tests"}

# package dir -> (import name, the packages of this repo it may import)
RULES: dict[str, tuple[str, frozenset[str]]] = {
    "contract": ("sdlc_contract", frozenset()),
    "control-plane": ("sdlc_control_plane", frozenset({"sdlc_contract"})),
    "worker-core": ("sdlc_worker", frozenset({"sdlc_contract"})),
    "worker-java": ("sdlc_worker_java", frozenset({"sdlc_worker", "sdlc_contract"})),
}
DIST = {
    "sdlc_contract": "sdlc-contract",
    "sdlc_control_plane": "sdlc-control-plane",
    "sdlc_worker": "sdlc-worker",
    "sdlc_worker_java": "sdlc-worker-java",
}
DB_ONLY = "sqlalchemy"  # only the control plane talks to the database


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
    return names


def _sources(package: str) -> list[Path]:
    return sorted((PACKAGES / package / "src").rglob("*.py"))


@pytest.mark.parametrize("package", sorted(RULES))
def test_package_imports_only_what_it_may(package: str) -> None:
    own, allowed = RULES[package]
    files = _sources(package)
    assert files
    bad = set()
    for path in files:
        for name in _imports(path):
            top = name.split(".")[0]
            if top in OURS and top != own and top not in allowed:
                bad.add(f"{path.relative_to(PACKAGES)}: {name}")
            if top == DB_ONLY and own != "sdlc_control_plane":
                bad.add(f"{path.relative_to(PACKAGES)}: {name}")
    assert not bad


@pytest.mark.parametrize("package", sorted(RULES))
def test_declared_dependencies_match_the_rules(package: str) -> None:
    own, allowed = RULES[package]
    project = tomllib.loads((PACKAGES / package / "pyproject.toml").read_text())["project"]
    declared = {dep.split("[")[0].split(">")[0].split("=")[0].strip() for dep in project.get("dependencies", [])}
    assert project["name"] == DIST[own]
    assert {d for d in declared if d in DIST.values()} == {DIST[a] for a in allowed}


def test_no_app_package_left() -> None:
    assert not (ROOT / "app").exists()


def test_worker_entry_points_exist() -> None:
    names = {p.name for p in _sources("worker-core")}
    assert {"cli.py", "wiring.py", "http_client.py", "settings.py"} <= names
