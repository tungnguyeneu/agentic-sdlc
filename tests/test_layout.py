import importlib

import pytest

MODULES = [
    "app.api",
    "app.core",
    "app.scm",
    "app.launcher",
    "app.db",
    "sdlc_contract",
    "sdlc_worker",
    "sdlc_worker.agents",
    "sdlc_worker.gates",
    "sdlc_worker.workspace",
    "sdlc_worker.stacks",
    "sdlc_worker_java",
]


@pytest.mark.parametrize("module", MODULES)
def test_package_imports(module: str) -> None:
    importlib.import_module(module)
