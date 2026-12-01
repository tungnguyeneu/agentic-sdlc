"""Write or check the contract files: `uv run python dev/contract_files.py [--write]`.

`packages/contract/schemas/<Name>.json` come from the contract's types, `packages/contract/openapi.json` from the
control plane's internal worker API. Without `--write` the command only reports files that differ (exit 1).
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "packages" / "contract"


def expected() -> dict[Path, str]:
    from sdlc_contract.schemas import SCHEMA_TYPES, schema_json
    from sdlc_control_plane.api.contract import internal_openapi_json
    from sdlc_control_plane.api.main import create_app
    from sdlc_control_plane.core.settings import Settings

    files = {CONTRACT / "schemas" / f"{name}.json": schema_json(name) + "\n" for name in SCHEMA_TYPES}
    app = create_app(Settings(_env_file=None, dispatcher_enabled=False, web_dir=None))
    files[CONTRACT / "openapi.json"] = internal_openapi_json(app) + "\n"
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    stale = []
    for path, text in expected().items():
        if not path.is_file() or path.read_text() != text:
            stale.append(path)
            if args.write:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
    for path in stale:
        print(f"{'wrote' if args.write else 'differs'}: {path.relative_to(ROOT)}")
    return 0 if args.write or not stale else 1


if __name__ == "__main__":
    sys.exit(main())
