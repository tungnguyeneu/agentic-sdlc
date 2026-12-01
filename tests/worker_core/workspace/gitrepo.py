"""Test helpers: build bare repositories with plain git (isolated from the user's git config)."""

import os
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

SAMPLE_FILES: Mapping[str, str] = {
    "settings.gradle": "rootProject.name = 'sample'\n",
    "build.gradle": "plugins { id 'java' }\n",
    "src/main/java/com/example/App.java": "package com.example;\n\npublic class App {}\n",
    "src/main/resources/application.properties": "app.name=sample\n",
    "src/test/java/com/example/AppTest.java": "package com.example;\n\nclass AppTest {}\n",
    "Jenkinsfile": "pipeline {}\n",
    ".gitattributes": "* text=auto\n",
    "README.md": "# sample\n",
}


def run_git(args: Sequence[str], cwd: Path) -> str:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(cwd),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }
    cmd = ["git", "-c", "user.name=test", "-c", "user.email=test@localhost", *args]
    return subprocess.run(cmd, cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


def make_remote(tmp: Path, files: Mapping[str, str], *, branch: str = "main", executable: Sequence[str] = ()) -> str:
    """Create a bare repository with one commit of `files`; return its file:// URL."""
    work = tmp / "seed"
    work.mkdir(parents=True)
    run_git(["init", "-q", "-b", branch], work)
    for rel, content in files.items():
        path = work / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        if rel in executable:
            path.chmod(0o755)
    run_git(["add", "-A"], work)
    run_git(["commit", "-q", "-m", "seed"], work)
    bare = tmp / "remote.git"
    run_git(["clone", "-q", "--bare", str(work), str(bare)], tmp)
    return f"file://{bare}"


def make_remote_from_dir(tmp: Path, src_dir: Path, *, branch: str = "main") -> str:
    """A bare repository with one commit of `src_dir` (its .gitignore applies; build outputs are left out)."""
    work = tmp / "seed"
    shutil.copytree(src_dir, work, ignore=shutil.ignore_patterns("build", ".gradle", "target"))
    run_git(["init", "-q", "-b", branch], work)
    run_git(["add", "-A"], work)
    run_git(["commit", "-q", "-m", "seed"], work)
    bare = tmp / "remote.git"
    run_git(["clone", "-q", "--bare", str(work), str(bare)], tmp)
    return f"file://{bare}"
