"""Stack packs by name. V1 ships only the Java pack."""

from collections.abc import Callable

from app.stacks.base import StackPack
from app.stacks.java import JavaPack

_PACKS: dict[str, Callable[[], StackPack]] = {"java": JavaPack}


def get_pack(stack: str) -> StackPack:
    """Raises `KeyError` for an unknown stack."""
    return _PACKS[stack]()
