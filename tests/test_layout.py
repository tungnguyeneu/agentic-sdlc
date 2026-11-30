import importlib

import pytest

AREAS = ["api", "core", "agents", "gates", "scm", "workspace", "stacks", "launcher", "worker", "db"]


@pytest.mark.parametrize("area", AREAS)
def test_area_package_imports(area: str) -> None:
    importlib.import_module(f"app.{area}")
