"""Worker entry point (dev, in-process): `python -m app.worker.main --run-id <id>`.

The only worker module allowed to use control-plane code: it wires the in-process ControlPlaneClient.
The Docker worker (M8) will use the HTTP client instead.
"""

import argparse
import logging

from app.core.settings import get_settings
from app.db.session import make_engine, make_session_factory
from app.launcher.inprocess import client_factory, default_worker_fn, run_inline
from sdlc_contract.states import RunStatus


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.worker.main", description="Run one queued run in-process.")
    parser.add_argument("--run-id", type=int, required=True)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    settings = get_settings()
    engine = make_engine(settings.database_url)
    try:
        session_factory = make_session_factory(engine)
        artifact_dir = settings.work_dir / "artifacts"
        status = run_inline(
            args.run_id,
            session_factory,
            default_worker_fn(settings),
            artifact_dir=artifact_dir,
            make_client=client_factory(settings, session_factory, artifact_dir),
        )
    finally:
        engine.dispose()
    print(f"run {args.run_id}: {status}")
    return 0 if status is RunStatus.DONE else 1


if __name__ == "__main__":
    raise SystemExit(main())
