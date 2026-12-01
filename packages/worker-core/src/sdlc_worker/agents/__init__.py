"""Agent runners and profiles (AgentRunner, OpenHands adapter).

Set before the SDK (and LiteLLM) is imported. None of these holds a secret; they are the only environment changes
the worker makes:
- OPENHANDS_SUPPRESS_BANNER: the SDK prints a banner on import otherwise.
- LITELLM_MODE=PRODUCTION: otherwise LiteLLM calls `load_dotenv()` at import and copies the repository's `.env`
  (tokens included) into the process environment (CLAUDE.md rule 4).
- LITELLM_LOCAL_MODEL_COST_MAP: use the bundled price list instead of fetching one from GitHub at import.
"""

import os

os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")
os.environ.setdefault("LITELLM_MODE", "PRODUCTION")
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
