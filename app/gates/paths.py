"""Path globs for allowlists and protected files.

`**` matches any characters including `/`; `*` and `?` never cross `/`. Case-sensitive, full-path match.
"""

import re
from functools import lru_cache

# Protected in every stack (architecture §3, §12.2). Stack packs add their own in M3.
ALWAYS_PROTECTED: tuple[str, ...] = (
    ".gitmodules",
    ".gitattributes",
    "**/.gitattributes",
    "Jenkinsfile",
    ".github/**",
    ".gitea/**",
    ".gitlab-ci.yml",
    "azure-pipelines.yml",
    "bitbucket-pipelines.yml",
    ".sdlc/config.yaml",
)


@lru_cache(maxsize=512)
def _compile(pattern: str) -> re.Pattern[str]:
    out: list[str] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out), re.DOTALL)


def glob_match(path: str, pattern: str) -> bool:
    return _compile(pattern).fullmatch(path) is not None


def matches_any(path: str, patterns: tuple[str, ...] | list[str]) -> bool:
    return any(glob_match(path, p) for p in patterns)
