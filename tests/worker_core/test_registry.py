import pytest


def test_java_is_found_through_the_entry_point() -> None:
    from sdlc_worker.stacks.registry import available_stacks, get_pack

    assert "java" in available_stacks()
    assert type(get_pack("java")).__module__.startswith("sdlc_worker_java")


def test_unknown_stack_names_it() -> None:
    from sdlc_worker.stacks.registry import get_pack

    with pytest.raises(KeyError, match="no stack pack installed for 'cobol'"):
        get_pack("cobol")
