"""Secret scan for added lines (architecture §12.2). Findings never contain the matched text."""

import re
from collections.abc import Sequence

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws-access-key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("github-token", re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}")),
    ("gitlab-token", re.compile(r"glpat-[A-Za-z0-9_-]{20,}")),
    ("anthropic-key", re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}")),
    ("openai-key", re.compile(r"sk-[A-Za-z0-9]{32,}")),
    ("slack-token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("sonar-token", re.compile(r"sq[uap]_[0-9a-f]{40}")),
    ("openrouter-key", re.compile(r"sk-or-v1-[0-9a-f]{64}")),
)
MIN_SECRET_LENGTH = 8


def scan_text(text: str, secret_values: Sequence[str]) -> list[str]:
    findings = [f"pattern: {name}" for name, pattern in SECRET_PATTERNS if pattern.search(text)]
    for index, value in enumerate(secret_values):
        if len(value) >= MIN_SECRET_LENGTH and value in text:
            findings.append(f"exact secret value {index}")
    return findings
