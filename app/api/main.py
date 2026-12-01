"""Control plane FastAPI application."""

import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.orm import Session, sessionmaker

from app.api.routes import approvals, events, internal, repositories, runs, work_items
from app.api.web import mount_web
from app.core.settings import Settings, get_settings
from app.db.session import make_engine, make_session_factory
from app.launcher.base import RunLauncher
from app.launcher.dispatcher import Dispatcher
from app.launcher.docker import DockerLauncher
from app.launcher.inprocess import InProcessLauncher, client_factory, default_worker_fn


def create_app(settings: Settings | None = None, session_factory: sessionmaker[Session] | None = None) -> FastAPI:
    """Build the app. Never connects to the database; the dispatcher starts in the lifespan."""
    settings = settings or get_settings()
    factory = session_factory or make_session_factory(make_engine(settings.database_url))

    artifact_dir = settings.work_dir / "artifacts"
    stop = threading.Event()  # set at shutdown: workers waiting for a human (in-process or over HTTP) return

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if not settings.dispatcher_enabled:
            try:
                yield
            finally:
                stop.set()
            return
        launcher: RunLauncher
        if settings.launcher == "docker":
            launcher = DockerLauncher(factory, settings, max_parallel=settings.max_parallel_runs)
            launcher.reconcile()
        else:
            launcher = InProcessLauncher(
                factory,
                max_parallel=settings.max_parallel_runs,
                worker_fn=default_worker_fn(settings),
                artifact_dir=artifact_dir,
                make_client=client_factory(settings, factory, artifact_dir, stop=stop),
            )
        app.state.launcher = launcher
        dispatcher = Dispatcher(
            factory,
            launcher,
            interval_s=settings.dispatch_interval_s,
            heartbeat_timeout_s=settings.heartbeat_timeout_s,
        )
        dispatcher.start()
        try:
            yield
        finally:
            dispatcher.stop()
            stop.set()  # workers waiting for a human return; their runs are INTERRUPTED at the next startup
            launcher.shutdown(wait=False)

    app = FastAPI(title="agentic-sdlc control plane", lifespan=lifespan)
    app.state.settings = settings
    app.state.session_factory = factory
    app.state.stop = stop
    app.state.internal_client = client_factory(settings, factory, artifact_dir, stop=stop)()

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        """Liveness only: never touches the database."""
        return {"status": "ok"}

    app.include_router(repositories.router)
    app.include_router(runs.router)
    app.include_router(work_items.router)
    app.include_router(approvals.router)
    app.include_router(events.router)
    app.include_router(internal.router)
    mount_web(app, settings.web_dir)  # last: API routes win
    return app


app = create_app()
