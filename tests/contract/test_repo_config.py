import pytest

from sdlc_contract.repo_config import InvalidRepoConfig, load_repo_config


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


def test_repo_config_budgets_formatter_and_new_caps() -> None:
    from sdlc_contract.repo_config import InvalidRepoConfig, load_repo_config

    config = load_repo_config({})
    assert config.budgets.max_tokens == 2_000_000
    assert config.formatter == "none"
    assert (config.retry_caps.plan, config.retry_caps.tests) == (3, 3)
    assert load_repo_config({"formatter": "spotless", "budgets": {"max_tokens": 5}}).budgets.max_tokens == 5
    for bad in ({"formatter": "prettier"}, {"budgets": {"max_tokens": 0}}):
        try:
            load_repo_config(bad)
        except InvalidRepoConfig:
            continue
        raise AssertionError(f"accepted {bad}")


def test_repo_config_coverage_branches_default_false() -> None:
    assert load_repo_config({}).coverage.branches is False
    assert load_repo_config({"coverage": {"branches": True}}).coverage.branches is True


def test_default_project_key() -> None:
    from sdlc_contract.repo_config import default_project_key

    assert default_project_key("file:///tmp/x/spring-sample.git") == "spring-sample"
    assert default_project_key("https://h/o/my repo") == "my-repo"
    assert default_project_key("https://h/o/123") == "sdlc-123"
    assert default_project_key("https://h/o/svc.git/") == "svc"


def test_repo_config_sonar_and_triage() -> None:
    config = load_repo_config({})
    assert (config.sonar.project_key, config.optional_gates.triage) == (None, False)
    config = load_repo_config({"sonar": {"project_key": "my-service"}, "optional_gates": {"triage": True}})
    assert (config.sonar.project_key, config.optional_gates.triage) == ("my-service", True)
    for bad in ("a b", "123", ""):
        with pytest.raises(InvalidRepoConfig):
            load_repo_config({"sonar": {"project_key": bad}})


def test_approve_plan_defaults_on() -> None:
    assert load_repo_config({}).optional_gates.approve_plan is True
    assert load_repo_config({"optional_gates": {"approve_plan": False}}).optional_gates.approve_plan is False
