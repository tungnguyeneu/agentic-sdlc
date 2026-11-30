"""Agent runners and profiles (AgentRunner, OpenHands adapter).

The SDK prints a banner on import unless this is set; it is not a secret and the only environment change the worker
makes.
"""

import os

os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")
