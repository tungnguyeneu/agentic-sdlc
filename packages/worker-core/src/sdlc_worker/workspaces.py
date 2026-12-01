"""Workspace factories for the worker (in-process dev layout)."""

import hashlib
from pathlib import Path

from sdlc_contract.client import JobSpec
from sdlc_worker.pipeline import WorkspaceFactory
from sdlc_worker.workspace.base import Workspace
from sdlc_worker.workspace.git import GitWorkspace


def local_workspace_factory(work_dir: Path, *, author_name: str, author_email: str) -> WorkspaceFactory:
    """`<work_dir>/runs/<run_id>/repo` (the clone) and `.../state` (never committed). Kept after the run."""

    def make(job: JobSpec) -> Workspace:
        run_dir = work_dir / "runs" / str(job.run_id)
        repo = run_dir / "repo"
        if repo.exists():
            raise FileExistsError(f"workspace for run {job.run_id} already exists")
        repo.mkdir(parents=True)
        (run_dir / "state").mkdir(parents=True, exist_ok=True)
        return GitWorkspace(repo, run_dir / "state", author_name=author_name, author_email=author_email)

    return make


def repo_cache_dir(work_dir: Path, repository_url: str) -> Path:
    """Per-repository build cache (architecture §11): never shared between repositories."""
    return work_dir / "cache" / hashlib.sha256(repository_url.encode()).hexdigest()[:16]
