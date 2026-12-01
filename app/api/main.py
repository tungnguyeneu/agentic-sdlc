"""Control plane FastAPI application."""

import functools
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import FastAPI
from sqlalchemy.orm import Session, sessionmaker

from app.api.routes import approvals, events, internal, repositories, runs, work_items
from app.api.web import mount_web
from app.api.worker_api import WorkerApi
from app.core.settings import Settings, get_settings
from app.db.session import make_engine, make_session_factory
from app.launcher.base import RunLauncher
from app.launcher.common import make_scm
from app.launcher.dispatcher import Dispatcher
from app.launcher.docker import DockerLauncher


def create_app(
    settings: Settings | None = None,
    session_factory: sessionmaker[Session] | None = None,
    *,
    launcher: RunLauncher | None = None,
) -> FastAPI:
    """Build the app. Never connects to the database; the dispatcher starts in the lifespan. `launcher` replaces the
    configured launcher (tests)."""
    settings = settings or get_settings()
    factory = session_factory or make_session_factory(make_engine(settings.database_url))

    artifact_dir = settings.work_dir / "artifacts"
    stop = threading.Event()  # set at shutdown: workers long-polling the internal API return

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if not settings.dispatcher_enabled:
            try:
                yield
            finally:
                stop.set()
            return
        if launcher is None:
            docker = DockerLauncher(factory, settings, max_parallel=settings.max_parallel_runs)
            docker.reconcile()
            active: RunLauncher = docker
        else:
            active = launcher
        app.state.launcher = active
        dispatcher = Dispatcher(
            factory,
            active,
            interval_s=settings.dispatch_interval_s,
            heartbeat_timeout_s=settings.heartbeat_timeout_s,
        )
        dispatcher.start()
        try:
            yield
        finally:
            dispatcher.stop()
            stop.set()  # long polls return; runs still active are INTERRUPTED at the next startup
            active.shutdown(wait=False)

    app = FastAPI(title="agentic-sdlc control plane", lifespan=lifespan)
    app.state.settings = settings
    app.state.session_factory = factory
    app.state.stop = stop
    app.state.worker_api = WorkerApi(
        factory,
        artifact_dir=artifact_dir,
        approval_expiry=timedelta(hours=settings.approval_expiry_h),
        scm=functools.partial(make_scm, settings),
        git_base_url=settings.git_base_url,
        stop=stop,
    )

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
