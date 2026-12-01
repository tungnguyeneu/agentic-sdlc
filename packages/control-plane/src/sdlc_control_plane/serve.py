"""`sdlc-control-plane [--host 127.0.0.1] [--port 8100]`: serve the control plane (API, UI, dispatcher)."""

import argparse


def main(argv: list[str] | None = None) -> int:
    import uvicorn

    parser = argparse.ArgumentParser(prog="sdlc-control-plane", description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="bind address (never 0.0.0.0 in V1)")
    parser.add_argument("--port", type=int, default=8100)
    args = parser.parse_args(argv)
    uvicorn.run("sdlc_control_plane.api.main:app", host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
