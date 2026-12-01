import importlib

import pytest

MODULES = [
    "sdlc_control_plane.api",
    "sdlc_control_plane.core",
    "sdlc_control_plane.scm",
    "sdlc_control_plane.launcher",
    "sdlc_control_plane.db",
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
