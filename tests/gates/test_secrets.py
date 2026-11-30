import pytest

from app.gates.secrets import SECRET_PATTERNS, scan_text

SAMPLES = {
    "private-key": "-----BEGIN RSA PRIVATE KEY-----",
    "aws-access-key": "id = AKIAABCDEFGHIJKLMNOP",
    "github-token": "token: ghp_" + "a" * 36,
    "gitlab-token": "glpat-" + "b" * 20,
    "anthropic-key": "sk-ant-" + "c" * 24,
    "openai-key": "sk-" + "d" * 40,
    "slack-token": "xoxb-1234567890-abc",
}


def test_every_pattern_has_a_sample() -> None:
    assert {name for name, _ in SECRET_PATTERNS} == set(SAMPLES)


@pytest.mark.parametrize(("name", "line"), list(SAMPLES.items()))
def test_patterns_found(name: str, line: str) -> None:
    findings = scan_text(f"x\n{line}\ny", [])
    assert f"pattern: {name}" in findings
    assert all(line not in f for f in findings)


def test_exact_value_found_and_redacted() -> None:
    findings = scan_text("password = s3cr3t-value-123\n", ["s3cr3t-value-123"])
    assert findings == ["exact secret value 0"]
    assert all("s3cr3t" not in f for f in findings)


def test_short_values_ignored() -> None:
    assert scan_text("abc abc", ["abc"]) == []
