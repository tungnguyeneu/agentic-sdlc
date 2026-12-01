"""The built Angular UI, served by the control plane (M7 design decision 4)."""

from pathlib import Path, PurePosixPath

from fastapi import FastAPI
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope


class SpaStaticFiles(StaticFiles):
    """Static files; an unknown app route (no file extension, not under api/ or internal/) gets index.html."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            return await super().get_response(path, scope)
        except HTTPException as exc:
            name = PurePosixPath(path).name
            top = path.split("/", 1)[0]
            if exc.status_code != 404 or top in ("api", "internal") or "." in name:
                raise
            return await super().get_response("index.html", scope)


def mount_web(app: FastAPI, web_dir: Path | None) -> bool:
    """Mount the UI at `/` (after every API route) when `web_dir` holds a build; True when mounted."""
    if web_dir is None or not (web_dir / "index.html").is_file():
        return False
    app.mount("/", SpaStaticFiles(directory=web_dir, html=True), name="web")
    return True
