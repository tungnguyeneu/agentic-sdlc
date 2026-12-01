import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2] / "packages" / "contract" / "src" / "sdlc_contract"
REPO_PACKAGES = {"app", "sdlc_control_plane", "sdlc_worker", "sdlc_worker_java"}


def _imports(path: pathlib.Path) -> list[str]:
    names: list[str] = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    return names


def test_contract_imports_nothing_from_the_repo() -> None:
    files = list(ROOT.rglob("*.py"))
    assert files
    bad = [f"{p.name}: {n}" for p in files for n in _imports(p) if n.split(".")[0] in REPO_PACKAGES]
    assert not bad


def test_run_ended_lives_in_the_contract() -> None:
    from sdlc_contract.errors import RunEnded
    from sdlc_contract.states import RunStatus

    assert RunEnded(RunStatus.CANCELLED, "x").status is RunStatus.CANCELLED
