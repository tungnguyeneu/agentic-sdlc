"""GitWorkspace: one repository per run, driven by worker code through sdlc_worker.workspace.gitcmd."""

import re
import subprocess
from pathlib import Path

from sdlc_contract.validation import validate_branch_name, validate_repo_url
from sdlc_worker.workspace.askpass import write_askpass
from sdlc_worker.workspace.base import ChangedPath
from sdlc_worker.workspace.gitcmd import SAFE_CONFIG, git, git_env


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8", "surrogateescape")


_HUNK = re.compile(rb"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_C_ESCAPES = {b"a": 7, b"b": 8, b"t": 9, b"n": 10, b"v": 11, b"f": 12, b"r": 13, b'"': 34, b"\\": 92}


def _unquote(raw: bytes) -> bytes:
    """Undo git's C-style path quoting (`"b/odd\\tname"`); unquoted paths are returned as they are."""
    if not (raw.startswith(b'"') and raw.endswith(b'"')):
        return raw
    body, out, i = raw[1:-1], bytearray(), 0
    while i < len(body):
        if body[i : i + 1] == b"\\" and i + 1 < len(body):
            nxt = body[i + 1 : i + 2]
            if nxt.isdigit():
                out.append(int(body[i + 1 : i + 4], 8))
                i += 4
                continue
            out.append(_C_ESCAPES.get(nxt, nxt[0]))
            i += 2
            continue
        out.append(body[i])
        i += 1
    return bytes(out)


class GitWorkspace:
    def __init__(self, root: Path, state_dir: Path, *, author_name: str, author_email: str) -> None:
        self._root = root
        self._state = state_dir
        self._identity = ("-c", f"user.name={author_name}", "-c", f"user.email={author_email}")

    @property
    def root(self) -> Path:
        return self._root

    @property
    def state_dir(self) -> Path:
        return self._state

    def _git(self, *args: str, check: bool = True) -> bytes:
        return git(list(args), cwd=self._root, home=self._state, check=check).stdout

    def squash(self, onto: str, message: str) -> str:
        """Replace the commits after `onto` with one commit (architecture §11: squash before push)."""
        self._git("reset", "--quiet", "--soft", onto)
        return self.commit_checkpoint(message)

    def _askpass_env(self, username: str | None, token_file: Path | None) -> dict[str, str] | None:
        if token_file is None:
            return None
        return {
            "GIT_ASKPASS": str(write_askpass(self._state)),
            "SDLC_GIT_USERNAME": username or "",
            "SDLC_GIT_TOKEN_FILE": str(token_file),
        }

    def push(self, url: str, branch: str, *, username: str | None = None, token_file: Path | None = None) -> None:
        """Push HEAD to `branch` on `url`. No force. The token, if any, is read from a file by GIT_ASKPASS."""
        validate_repo_url(url)
        validate_branch_name(branch)
        git(
            ["push", "--quiet", "--", url, f"HEAD:refs/heads/{branch}"],
            cwd=self._root,
            home=self._state,
            extra_env=self._askpass_env(username, token_file),
        )

    def read_at(self, rev: str, path: str, *, max_bytes: int) -> bytes | None:
        spec = f"{rev}:{path}"
        if git(["cat-file", "-e", spec], cwd=self._root, home=self._state, check=False).returncode != 0:
            return None
        # Streamed: a huge blob is never held in memory, only its first max_bytes + 1 bytes.
        with subprocess.Popen(
            ["git", *SAFE_CONFIG, "cat-file", "blob", spec],
            cwd=self._root,
            env=git_env(self._state),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as proc:
            assert proc.stdout is not None
            data = proc.stdout.read(max_bytes + 1)
            proc.kill()
        return data

    def fetch(self, url: str, branch: str, *, username: str | None = None, token_file: Path | None = None) -> str:
        validate_repo_url(url)
        validate_branch_name(branch)
        git(
            ["fetch", "--quiet", "--no-tags", "--", url, f"+refs/heads/{branch}:refs/sdlc/remote"],
            cwd=self._root,
            home=self._state,
            extra_env=self._askpass_env(username, token_file),
        )
        return _decode(self._git("rev-parse", "refs/sdlc/remote^{commit}")).strip()

    def fast_forward(self, sha: str) -> None:
        self._git("merge", "--quiet", "--ff-only", "--no-edit", sha)

    def merge_base(self, a: str, b: str) -> str:
        return _decode(self._git("merge-base", "--end-of-options", a, b)).strip()

    def clone(self, url: str, base_branch: str, *, username: str | None = None, token_file: Path | None = None) -> str:
        validate_repo_url(url)
        validate_branch_name(base_branch)
        self._state.mkdir(parents=True, exist_ok=True)
        self._root.parent.mkdir(parents=True, exist_ok=True)
        git(
            ["clone", "--quiet", "--no-recurse-submodules", "--branch", base_branch, "--", url, str(self._root)],
            cwd=self._root.parent,
            home=self._state,
            extra_env=self._askpass_env(username, token_file),
        )
        return self.head()

    def create_branch(self, name: str) -> None:
        validate_branch_name(name)
        self._git("switch", "--quiet", "-c", name)

    def head(self) -> str:
        return _decode(self._git("rev-parse", "HEAD")).strip()

    def stage_all(self) -> None:
        self._git("add", "-A")

    def commit_checkpoint(self, message: str) -> str:
        staged = git(["diff", "--cached", "--quiet"], cwd=self._root, home=self._state, check=False)
        if staged.returncode != 0:
            self._git(*self._identity, "commit", "--quiet", "--no-verify", "--no-gpg-sign", "-m", message)
        return self.head()

    def reset_to(self, sha: str) -> None:
        self._git("reset", "--quiet", "--hard", sha)
        self._git("clean", "-ffdxq")  # -ff: also nested repositories

    def is_ancestor(self, sha: str) -> bool:
        result = git(["merge-base", "--is-ancestor", sha, "HEAD"], cwd=self._root, home=self._state, check=False)
        return result.returncode == 0

    def changed_paths(self, base: str) -> list[ChangedPath]:
        out = self._git(
            "diff", "--cached", "--raw", "-z", "--no-renames", "--no-ext-diff", "--ignore-submodules=none", base
        )
        tokens = out.split(b"\0")
        changes: list[ChangedPath] = []
        for meta, path in zip(tokens[0::2], tokens[1::2], strict=False):
            if not meta.startswith(b":"):
                continue
            _old_mode, new_mode, _old_sha, _new_sha, status = _decode(meta[1:]).split(" ")
            changes.append(ChangedPath(status=status[:1], path=_decode(path), new_mode=new_mode))
        return changes

    def added_text(self, base: str) -> str:
        """Added lines of every changed file, binary or not; diff attributes and textconv are ignored."""
        out = self._git(
            "diff",
            "--cached",
            "-U0",
            "--text",
            "--no-textconv",
            "--no-ext-diff",
            "--no-color",
            "--ignore-submodules=none",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            base,
        )
        added: list[str] = []
        in_hunk = False
        for line in out.decode("utf-8", "replace").split("\n"):
            if line.startswith("diff --git "):
                in_hunk = False
            elif line.startswith("@@"):
                in_hunk = True
            elif in_hunk and line.startswith("+"):
                added.append(line[1:])
        return "\n".join(added)

    def changed_lines(self, base: str) -> dict[str, set[int]]:
        """New-side line numbers added or modified since `base` (committed and staged). Deletions add nothing."""
        out = self._git(
            "diff",
            "--cached",
            "-U0",
            "--text",
            "--no-textconv",
            "--no-ext-diff",
            "--no-color",
            "--no-renames",
            "--ignore-submodules=none",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            base,
        )
        result: dict[str, set[int]] = {}
        current: set[int] | None = None
        in_header = False  # between `diff --git` and the file's first hunk; later `+++ ` lines are content
        for line in out.split(b"\n"):
            if line.startswith(b"diff --git "):
                current, in_header = None, True
            elif in_header and line.startswith(b"@@"):
                in_header = False
            if in_header and line.startswith(b"+++ "):
                # git ends the name with a TAB when it contains a space; a literal TAB in a name is always quoted.
                target = _unquote(line[4:].removesuffix(b"\t"))
                current = None if target == b"/dev/null" else result.setdefault(_decode(target[2:]), set())
            elif current is not None and (match := _HUNK.match(line)):
                start, count = int(match[1]), int(match[2] or b"1")
                current.update(range(start, start + count))
        return {path: lines for path, lines in result.items() if lines}

    def diff_text(self, base: str, *, max_chars: int) -> tuple[str, bool]:
        out = self._git("diff", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames", base, "HEAD")
        text = out.decode("utf-8", "replace")
        return (text, False) if len(text) <= max_chars else (text[:max_chars], True)

    def untracked_or_ignored(self) -> list[str]:
        """Files on disk that `add -A` did not stage: untracked, ignored or excluded."""
        out = self._git("status", "--porcelain=v1", "-z", "--ignored=matching", "--untracked-files=all")
        tokens = out.split(b"\0")
        paths: list[str] = []
        i = 0
        while i < len(tokens):
            entry = tokens[i]
            i += 1
            if len(entry) < 4:
                continue
            code, path = entry[:2], _decode(entry[3:])
            if code[:1] in (b"R", b"C"):
                i += 1  # rename/copy entries carry the old path as the next token
            if code in (b"??", b"!!"):
                paths.append(path)
        return paths
