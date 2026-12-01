"""The internal API's contract version: workers send it on every call; the control plane refuses other majors."""

CONTRACT_VERSION = 1
CONTRACT_HEADER = "X-SDLC-Contract"
