"""Control plane FastAPI application."""

from fastapi import FastAPI


def create_app() -> FastAPI:
    app = FastAPI(title="agentic-sdlc control plane")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        """Liveness only: never touches the database."""
        return {"status": "ok"}

    return app


app = create_app()
