import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
WORKER_SIDE = (ROOT / "packages" / "worker-core" / "src", ROOT / "packages" / "worker-java" / "src")
FORBIDDEN = (
    "sqlalchemy",
    "app.db",
    "app.core.runs",
    "app.core.queue",
    "app.core.approvals",
    "app.core.mailbox_service",
    "app.launcher",
    "app.api",
    "app.scm",
)


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_worker_does_not_import_db_code() -> None:
    files = [p for d in WORKER_SIDE for p in d.rglob("*.py")]
    assert files
    bad = {
        f"{p.name}: {name}"
        for p in files
        for name in _imports(p)
        if any(name == f or name.startswith(f + ".") for f in FORBIDDEN)
    }
    assert not bad


def test_worker_container_modules_are_scanned() -> None:
    files = {p.name for d in WORKER_SIDE for p in d.rglob("*.py")}
    assert {"cli.py", "wiring.py", "http_client.py"} <= files


def _bad(files: list[Path], forbidden: tuple[str, ...]) -> set[str]:
    return {
        f"{p.name}: {name}"
        for p in files
        for name in _imports(p)
        if any(name == f or name.startswith(f + ".") for f in forbidden)
    }


def test_control_plane_imports_no_worker_code() -> None:
    files = list(APP.rglob("*.py"))
    assert files
    assert not _bad(files, ("sdlc_worker", "sdlc_worker_java"))


def test_worker_imports_no_control_plane_code() -> None:
    files = [p for d in WORKER_SIDE for p in d.rglob("*.py")]
    assert not _bad(files, ("app", "sdlc_control_plane", "sqlalchemy"))
