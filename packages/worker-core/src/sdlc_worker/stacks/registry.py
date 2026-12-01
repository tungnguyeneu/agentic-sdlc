"""Stack packs by name, found through the `agentic_sdlc.stacks` entry points of the installed packages."""

from importlib.metadata import entry_points

from sdlc_worker.stacks.base import StackPack

GROUP = "agentic_sdlc.stacks"


def available_stacks() -> list[str]:
    return sorted(ep.name for ep in entry_points(group=GROUP))


def get_pack(stack: str, *, timeout_s: float = 1800) -> StackPack:
    """Raises `KeyError` when no installed package provides `stack`. `timeout_s` bounds each gate command."""
    found = [ep for ep in entry_points(group=GROUP) if ep.name == stack]
    if not found:
        raise KeyError(f"no stack pack installed for {stack!r}")
    pack: StackPack = found[0].load()(timeout_s=timeout_s)
    return pack
