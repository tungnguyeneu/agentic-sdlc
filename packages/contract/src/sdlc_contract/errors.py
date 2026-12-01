"""Errors both sides of the contract raise and handle."""

from sdlc_contract.states import RunStatus


class RunEnded(Exception):
    """The human (or the expiry sweep) ended the run while the worker waited; the control plane already set
    `status`, so the worker returns it without calling finish_run."""

    def __init__(self, status: RunStatus, reason: str) -> None:
        super().__init__(reason)
        self.status = status
