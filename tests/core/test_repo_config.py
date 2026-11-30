import pytest

from app.core.repo_config import InvalidRepoConfig, load_repo_config


def test_defaults() -> None:
    config = load_repo_config({})
    assert (config.stack, config.build_tool, config.coverage.threshold) == ("java", None, 0.9)
    assert (config.retry_caps.build, config.retry_caps.global_) == (3, 6)


def test_overrides_and_unknown() -> None:
    config = load_repo_config({"coverage": {"threshold": 0.8}, "retry_caps": {"global": 2}, "autonomy": "x"})
    assert (config.coverage.threshold, config.retry_caps.global_, config.retry_caps.style) == (0.8, 2, 3)


@pytest.mark.parametrize(
    "raw",
    [
        {"coverage": {"threshold": 2}},
        {"retry_caps": {"build": -1}},
        {"stack": "cobol"},
        {"build_tool": "ant"},
    ],
)
def test_invalid(raw: dict[str, object]) -> None:
    with pytest.raises(InvalidRepoConfig):
        load_repo_config(raw)
