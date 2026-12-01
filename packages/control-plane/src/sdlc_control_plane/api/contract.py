"""The internal worker API's OpenAPI document: the HTTP half of the contract (`packages/contract/openapi.json`)."""

import json
from typing import Any

from fastapi import FastAPI

INTERNAL_PREFIX = "/internal/v1/"


def _refs(node: Any, found: set[str]) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            found.add(ref.rsplit("/", 1)[1])
        for value in node.values():
            _refs(value, found)
    elif isinstance(node, list):
        for value in node:
            _refs(value, found)


def internal_openapi(app: FastAPI) -> dict[str, Any]:
    """The app's OpenAPI document with only the internal worker API and the schemas it references."""
    full = app.openapi()
    paths = {path: item for path, item in full["paths"].items() if path.startswith(INTERNAL_PREFIX)}
    schemas: dict[str, Any] = full.get("components", {}).get("schemas", {})
    needed: set[str] = set()
    _refs(paths, needed)
    pending = list(needed)
    while pending:
        name = pending.pop()
        more: set[str] = set()
        _refs(schemas.get(name, {}), more)
        for extra in more - needed:
            needed.add(extra)
            pending.append(extra)
    document: dict[str, Any] = {
        "openapi": full["openapi"],
        "info": {"title": "agentic-sdlc internal worker API", "version": "1"},
        "paths": paths,
    }
    if needed:
        document["components"] = {"schemas": {name: schemas[name] for name in sorted(needed)}}
    return document


def internal_openapi_json(app: FastAPI) -> str:
    return json.dumps(internal_openapi(app), indent=2, sort_keys=True)
