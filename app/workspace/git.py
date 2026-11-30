"""GitWorkspace: one repository per run, driven by worker code through app.workspace.gitcmd."""

from pathlib import Path

from app.core.validation import validate_branch_name, validate_repo_url
from app.workspace.askpass import write_askpass
from app.workspace.base import ChangedPath
from app.workspace.gitcmd import git


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8", "surrogateescape")


class GitWorkspace:
    def __init__(self, root: Path, state_dir: Path, *, author_name: str, author_email: str) -> None:
        self._root = root
        self._state = state_dir
        self._identity = ("-c", f"user.name={author_name}", "-c", f"user.email={author_email}")

    @property
    def root(self) -> Path:
        return self._root

    def _git(self, *args: str, check: bool = True) -> bytes:
        return git(list(args), cwd=self._root, home=self._state, check=check).stdout

    def squash(self, onto: str, message: str) -> str:
        """Replace the commits after `onto` with one commit (architecture §11: squash before push)."""
        self._git("reset", "--quiet", "--soft", onto)
        return self.commit_checkpoint(message)

    def push(self, url: str, branch: str, *, username: str | None = None, token_file: Path | None = None) -> None:
        """Push HEAD to `branch` on `url`. No force. The token, if any, is read from a file by GIT_ASKPASS."""
        validate_repo_url(url)
        validate_branch_name(branch)
        extra_env: dict[str, str] | None = None
        if token_file is not None:
            extra_env = {
                "GIT_ASKPASS": str(write_askpass(self._state)),
                "SDLC_GIT_USERNAME": username or "",
                "SDLC_GIT_TOKEN_FILE": str(token_file),
            }
        git(
            ["push", "--quiet", "--", url, f"HEAD:refs/heads/{branch}"],
            cwd=self._root,
            home=self._state,
            extra_env=extra_env,
        )

    def clone(self, url: str, base_branch: str) -> str:
        validate_repo_url(url)
        validate_branch_name(base_branch)
        self._state.mkdir(parents=True, exist_ok=True)
        self._root.parent.mkdir(parents=True, exist_ok=True)
        git(
            ["clone", "--quiet", "--no-recurse-submodules", "--branch", base_branch, "--", url, str(self._root)],
            cwd=self._root.parent,
            home=self._state,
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
        self._git("clean", "-fdxq")

    def is_ancestor(self, sha: str) -> bool:
        result = git(["merge-base", "--is-ancestor", sha, "HEAD"], cwd=self._root, home=self._state, check=False)
        return result.returncode == 0

    def changed_paths(self, base: str) -> list[ChangedPath]:
        out = self._git("diff", "--cached", "--raw", "-z", "--no-renames", "--no-ext-diff", base)
        tokens = out.split(b"\0")
        changes: list[ChangedPath] = []
        for meta, path in zip(tokens[0::2], tokens[1::2], strict=False):
            if not meta.startswith(b":"):
                continue
            _old_mode, new_mode, _old_sha, _new_sha, status = _decode(meta[1:]).split(" ")
            changes.append(ChangedPath(status=status[:1], path=_decode(path), new_mode=new_mode))
        return changes

    def added_text(self, base: str) -> str:
        out = self._git("diff", "--cached", "-U0", "--no-ext-diff", "--no-color", base)
        lines = out.decode("utf-8", "replace").splitlines()
        return "\n".join(
            line[1:] for line in lines if line.startswith("+") and not line.startswith(("+++ b/", "+++ /dev/null"))
        )
