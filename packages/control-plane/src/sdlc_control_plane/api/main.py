"""Control plane FastAPI application."""

import functools
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import FastAPI
from sqlalchemy.orm import Session, sessionmaker

from sdlc_control_plane.api.routes import approvals, events, internal, repositories, runs, work_items
from sdlc_control_plane.api.web import mount_web
from sdlc_control_plane.api.worker_api import WorkerApi
from sdlc_control_plane.core.settings import Settings, allowed_launchers, get_settings
from sdlc_control_plane.db.session import make_engine, make_session_factory
from sdlc_control_plane.launcher.base import RunLauncher
from sdlc_control_plane.launcher.common import make_scm
from sdlc_control_plane.launcher.dispatcher import Dispatcher
from sdlc_control_plane.launcher.docker import DockerLauncher
from sdlc_control_plane.launcher.local import LocalLauncher
from sdlc_control_plane.launcher.router import LauncherRouter


def _launchers(settings: Settings, factory: sessionmaker[Session]) -> RunLauncher:
    """The enabled launchers (`SDLC_LAUNCHERS`) behind a router that follows each run's `launcher`."""
    enabled: dict[str, RunLauncher] = {}
    for name in sorted(allowed_launchers(settings)):
        if name == "docker":
            docker = DockerLauncher(factory, settings, max_parallel=settings.max_parallel_runs)
            docker.reconcile()
            enabled[name] = docker
        else:
            enabled[name] = LocalLauncher(factory, settings, max_parallel=settings.max_parallel_runs)
    return LauncherRouter(factory, enabled)


def create_app(
    settings: Settings | None = None,
    session_factory: sessionmaker[Session] | None = None,
    *,
    launcher: RunLauncher | None = None,
) -> FastAPI:
    """Build the app. Never connects to the database; the dispatcher starts in the lifespan. `launcher` replaces the
    configured launcher (tests)."""
    settings = settings or get_settings()
    allowed_launchers(settings)  # a wrong SDLC_LAUNCHER / SDLC_LAUNCHERS fails at startup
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
        active = launcher if launcher is not None else _launchers(settings, factory)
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
