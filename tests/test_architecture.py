import ast
from pathlib import Path

WORKER = Path(__file__).resolve().parents[1] / "app" / "worker"
FORBIDDEN = ("sqlalchemy", "app.db", "app.core.runs", "app.core.queue", "app.launcher", "app.api")


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_worker_does_not_import_db_code() -> None:
    files = [p for p in WORKER.rglob("*.py") if p.name != "main.py"]
    assert files
    bad = {
        f"{p.name}: {name}"
        for p in files
        for name in _imports(p)
        if any(name == f or name.startswith(f + ".") for f in FORBIDDEN)
    }
    assert not bad
