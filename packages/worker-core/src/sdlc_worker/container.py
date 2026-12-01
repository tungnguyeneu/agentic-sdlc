"""Worker entry point in a container: `python -m sdlc_worker.container --run-id <id>` (M8 design decision 4).

Settings come from the environment (no `.env` in the image); secrets are files under /run/secrets/. The worker talks to
the control plane only through the internal HTTP API with its run-scoped token.
"""

import argparse
import logging
import os
import sys
from pathlib import Path

import httpx

from app.core.settings import Settings
from sdlc_worker.http_client import HttpControlPlaneClient, redact
from sdlc_worker.wiring import build_worker


def make_http(base_url: str) -> httpx.Client:
    return httpx.Client(base_url=base_url.rstrip("/"), timeout=60)


def _secret_values(settings: Settings) -> list[str]:
    values = []
    for path in (settings.llm_api_key_file, settings.sonar_token_file, settings.git_token_file):
        if path is not None and path.is_file():
            values.append(path.read_text().strip())
    return [v for v in values if v]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m sdlc_worker.container", description="Run one run.")
    parser.add_argument("--run-id", type=int, default=int(os.environ.get("SDLC_RUN_ID", "0")))
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = Settings(_env_file=None)
    home = os.environ.get("HOME")
    if home:
        Path(home).mkdir(parents=True, exist_ok=True)  # on the /tmp tmpfs: the root filesystem is read-only
    if args.run_id <= 0 or settings.run_token_file is None:
        print("worker needs --run-id (or SDLC_RUN_ID) and SDLC_RUN_TOKEN_FILE", file=sys.stderr)
        return 2
    secrets = _secret_values(settings)
    http = make_http(settings.control_plane_url)
    try:
        client = HttpControlPlaneClient(
            settings.control_plane_url, args.run_id, Path(settings.run_token_file), http=http, secret_values=secrets
        )
        secrets.append(Path(settings.run_token_file).read_text().strip())
        try:
            status = build_worker(settings)(args.run_id, client)
        finally:
            try:
                client.close()
            except Exception as exc:  # the control plane may be gone; the run is then interrupted there
                print(f"could not flush logs: {type(exc).__name__}", file=sys.stderr)
    except Exception as exc:
        print(f"worker failed: {type(exc).__name__}: {redact(str(exc), secrets)}", file=sys.stderr)
        return 1
    finally:
        http.close()
    print(f"run {args.run_id}: {status}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
