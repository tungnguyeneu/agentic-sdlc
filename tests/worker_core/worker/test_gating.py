"""Gate runner helpers."""

from pathlib import Path

from sdlc_worker.gating import sonar_lock_path


def test_sonar_lock_keyed_on_server_and_project(tmp_path: Path) -> None:
    """Two clones of one Sonar project (different repository URLs) must share the lock; the analysis is per project."""
    a = sonar_lock_path(tmp_path, "http://127.0.0.1:9000", "spring-sample")
    assert a == sonar_lock_path(tmp_path, "http://127.0.0.1:9000/", "spring-sample")
    assert a != sonar_lock_path(tmp_path, "http://127.0.0.1:9000", "other")
    assert a != sonar_lock_path(tmp_path, "http://sonar.other:9000", "spring-sample")
    assert a.parent == tmp_path / "sonar-locks" and a.suffix == ".lock"
