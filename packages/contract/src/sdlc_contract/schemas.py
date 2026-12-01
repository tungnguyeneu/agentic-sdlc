"""JSON Schemas of the contract's data types: the language-neutral form of the contract.

`packages/contract/schemas/<Name>.json` are generated from these types (`dev/contract_files.py --write`) and checked
by a test, so another implementation of either side can generate its types from them.
"""

import json
from typing import Any

from pydantic import TypeAdapter

from sdlc_contract.client import JobSpec, StageReport
from sdlc_contract.human import HumanReply, HumanRequest
from sdlc_contract.mailbox import MailMessage
from sdlc_contract.plan import PlanDoc
from sdlc_contract.repo_config import RepoConfig

SCHEMA_TYPES: dict[str, Any] = {
    "JobSpec": JobSpec,
    "StageReport": StageReport,
    "HumanRequest": HumanRequest,
    "HumanReply": HumanReply,
    "MailMessage": MailMessage,
    "PlanDoc": PlanDoc,
    "RepoConfig": RepoConfig,
}


def schema(name: str) -> dict[str, Any]:
    document: dict[str, Any] = TypeAdapter(SCHEMA_TYPES[name]).json_schema()
    return document


def schema_json(name: str) -> str:
    return json.dumps(schema(name), indent=2, sort_keys=True)
