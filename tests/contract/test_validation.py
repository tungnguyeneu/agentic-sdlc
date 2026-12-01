import pytest

from sdlc_contract.validation import InvalidInput, run_branch_name, validate_branch_name, validate_repo_url


@pytest.mark.parametrize(
    "url",
    [
        "https://localhost:3000/sdlc/x.git",
        "http://localhost:3000/sdlc/x.git",
        "ssh://git@localhost:2222/sdlc/x.git",
        "file:///tmp/r.git",
    ],
)
def test_valid_urls(url: str) -> None:
    assert validate_repo_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "ext::sh -c touch% /tmp/x",
        "--upload-pack=touch /tmp/x",
        "-u",
        "git@host:x.git",
        "https://u:p@host/x.git",
        "https://u@host/x.git",
        "ssh://git:pw@host/x.git",
        "ftp://h/x",
        "file://",
        "/tmp/r.git",
        "https://host/x\n.git",
        "https://host/x .git",
        "fd::17",
        "https:///x.git",
        "",
    ],
)
def test_validation_rejects_hostile_input(url: str) -> None:
    with pytest.raises(InvalidInput):
        validate_repo_url(url)


@pytest.mark.parametrize("name", ["main", "release/1.2", "agent/wi-7", "feature_x", "v1.0"])
def test_valid_branches(name: str) -> None:
    assert validate_branch_name(name) == name


@pytest.mark.parametrize(
    "name", ["-x", "a..b", "a.lock", ".hidden", "a/.b", "a/", "/a", "a//b", "a b", "a@{1}", "", "x" * 256, "a.", "a~1"]
)
def test_invalid_branches(name: str) -> None:
    with pytest.raises(InvalidInput):
        validate_branch_name(name)


def test_run_branch_name() -> None:
    assert run_branch_name(7) == "agent/wi-7"
