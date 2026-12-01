"""`changes.json`: the full before and after text of each changed file (M7 design decision 3).

The UI shows it in a side-by-side diff, so inline comments carry real file line numbers. Binary or non-UTF-8 files
and files over the caps carry no text.
"""

import json
from collections.abc import Collection
from typing import Any

from sdlc_worker.workspace.base import Workspace

BINARY_SNIFF_BYTES = 8000
_STATUS = {"A": "added", "D": "deleted"}


def _text(raw: bytes | None, max_chars: int) -> tuple[str | None, bool, bool]:
    """(text, binary, too_large) for one side of a file."""
    if raw is None:
        return None, False, False
    if b"\0" in raw[:BINARY_SNIFF_BYTES]:
        return None, True, False
    if len(raw) > max_chars * 4:
        return None, False, True
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, True, False
    return (None, False, True) if len(text) > max_chars else (text, False, False)


def collect_changes(
    ws: Workspace,
    base: str,
    *,
    flagged: Collection[str],
    max_file_chars: int = 200_000,
    max_total_chars: int = 2_000_000,
) -> dict[str, Any]:
    """Every path changed between `base` and HEAD (the index after a checkpoint), with both texts when shown."""
    head = ws.head()
    files: list[dict[str, Any]] = []
    total = 0
    for change in sorted(ws.changed_paths(base), key=lambda c: c.path):
        status = _STATUS.get(change.status, "modified")
        max_bytes = max_file_chars * 4
        before = ws.read_at(base, change.path, max_bytes=max_bytes) if status != "added" else None
        after = ws.read_at(head, change.path, max_bytes=max_bytes) if status != "deleted" else None
        original, binary_a, large_a = _text(before, max_file_chars)
        modified, binary_b, large_b = _text(after, max_file_chars)
        binary = binary_a or binary_b
        size = len(original or "") + len(modified or "")
        truncated = not binary and (large_a or large_b or total + size > max_total_chars)
        if binary or truncated:
            original = modified = None
        else:
            total += size
        files.append(
            {
                "path": change.path,
                "status": status,
                "binary": binary,
                "truncated": truncated,
                "flagged": change.path in flagged,
                "original": original,
                "modified": modified,
            }
        )
    return {"base": base, "head": head, "files": files}


def changes_json(changes: dict[str, Any]) -> bytes:
    """UTF-8 as is: escaping non-ASCII would make the artifact up to 6x the text and past the download cap."""
    return json.dumps(changes, ensure_ascii=False).encode()
