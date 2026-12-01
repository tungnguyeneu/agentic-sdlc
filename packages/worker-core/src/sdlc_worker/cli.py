"""`sdlc-worker --run-id N --control-plane URL --token-file PATH`: run one run against the control plane.

The same program runs as a local subprocess (dev) and in a worker image. Settings come from SDLC_* variables;
secrets are files. The worker talks to the control plane only through the internal HTTP API with its run token.
"""

import argparse
import logging
import os
import sys
from pathlib import Path

import httpx

from sdlc_worker.http_client import HttpControlPlaneClient, redact
from sdlc_worker.prompts import PromptError, check_all, default_common_dir
from sdlc_worker.settings import WorkerSettings
from sdlc_worker.stacks.registry import available_stacks, get_pack
from sdlc_worker.wiring import build_worker


def make_http(base_url: str) -> httpx.Client:
    return httpx.Client(base_url=base_url.rstrip("/"), timeout=60)


def _secret_values(settings: WorkerSettings, token_file: Path) -> list[str]:
    values = []
    for path in (settings.llm_api_key_file, settings.sonar_token_file, settings.git_token_file, token_file):
        if path is not None and path.is_file():
            values.append(path.read_text().strip())
    return [v for v in values if v]


def check_prompts(settings: WorkerSettings) -> None:
    """Every step's prompts load, for the common files and each installed stack (raises `PromptError`)."""
    common = settings.prompts_dir / "common" if settings.prompts_dir is not None else default_common_dir()
    for stack in available_stacks():
        check_all(common, get_pack(stack).prompts_dir(), stack_name=stack)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sdlc-worker", description="Run one run of the agentic-sdlc pipeline.")
    parser.add_argument("--run-id", type=int, default=int(os.environ.get("SDLC_RUN_ID", "0") or 0))
    parser.add_argument("--control-plane", default=os.environ.get("SDLC_CONTROL_PLANE_URL", "http://127.0.0.1:8100"))
    parser.add_argument("--token-file", type=Path, default=os.environ.get("SDLC_RUN_TOKEN_FILE") or None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.run_id <= 0 or args.token_file is None:
        print("sdlc-worker needs --run-id (>0) and --token-file (or SDLC_RUN_ID, SDLC_RUN_TOKEN_FILE)", file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    home = os.environ.get("HOME")
    if home:
        Path(home).mkdir(parents=True, exist_ok=True)  # in a container HOME is on the /tmp tmpfs
    settings = WorkerSettings()
    try:
        check_prompts(settings)
    except PromptError as exc:
        print(f"worker prompts are broken: {exc}", file=sys.stderr)
        return 1
    token_file = Path(args.token_file)
    secrets = _secret_values(settings, token_file)
    http = make_http(args.control_plane)
    try:
        client = HttpControlPlaneClient(args.control_plane, args.run_id, token_file, http=http, secret_values=secrets)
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
