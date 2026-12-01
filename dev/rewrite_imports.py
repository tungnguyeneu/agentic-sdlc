"""Rewrite module paths after a move: `uv run python dev/rewrite_imports.py MAPPING PATH...`.

MAPPING has one `old.module = new.module` per line (`#` comments allowed). Every dotted name that equals an old module
or starts with it followed by `.` is rewritten, longest old name first, in `.py`, `.ini`, `.toml` and `.cfg` files
under the given paths. Running it twice changes nothing.
"""

import re
import sys
from pathlib import Path

SUFFIXES = {".py", ".ini", ".toml", ".cfg"}
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".superpowers", "dist"}


def load_mapping(path: Path) -> list[tuple[str, str]]:
    pairs = []
    for raw in path.read_text().splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        old, _, new = (part.strip() for part in line.partition("="))
        if not old or not new:
            raise ValueError(f"bad mapping line: {raw!r}")
        pairs.append((old, new))
    return sorted(pairs, key=lambda p: len(p[0]), reverse=True)


def rewrite(text: str, pairs: list[tuple[str, str]]) -> str:
    if not pairs:
        return text
    by_old = dict(pairs)
    pattern = re.compile(r"(?<![\w.])(" + "|".join(re.escape(old) for old, _ in pairs) + r")(?![\w])")
    return pattern.sub(lambda m: by_old[m.group(1)], text)


def files(paths: list[Path]) -> list[Path]:
    found = []
    for root in paths:
        if root.is_file():
            found.append(root)
            continue
        for path in root.rglob("*"):
            if path.is_file() and path.suffix in SUFFIXES and not SKIP_DIRS & set(path.parts):
                found.append(path)
    return found


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    pairs = load_mapping(Path(argv[0]))
    changed = 0
    for path in files([Path(p) for p in argv[1:]]):
        text = path.read_text()
        new = rewrite(text, pairs)
        if new != text:
            path.write_text(new)
            changed += 1
    print(f"rewrote {changed} file(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
