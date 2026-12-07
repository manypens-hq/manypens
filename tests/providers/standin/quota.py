"""A quota policy of its own: small images and imports, few MCP calls, invalid access keys, and
failed sign-ins, each with a message of its own; with STANDIN_API_REQUESTS set, also that many
requests to the API (with a message); with STANDIN_BOARDS set, that many boards per workspace
(with a message unless STANDIN_BOARDS_MESSAGE is set and empty); every other limit as built in.
Every question is written as a line of JSON to the file STANDIN_QUOTAS (name, built-in value,
workspace, account)."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from manypens.extensions import Limit, Quota, QuotaPolicy

IMAGE_BYTES = 2000
IMAGE_MESSAGE = "Images on this plan are at most 2 kB."
IMPORT_BYTES = 5000
IMPORT_MESSAGE = "Imports on this plan are at most 5 kB."
MCP_CALLS = 3
MCP_MESSAGE = "This plan allows three tool calls a minute."
INVALID_KEYS = 2
INVALID_KEYS_MESSAGE = "This plan allows two wrong keys, then a pause."
LOGIN_FAILURES = 3
LOGIN_FAILURES_MESSAGE = "This plan allows three failed sign-ins, then a pause."
API_REQUESTS_MESSAGE = "This plan allows a few requests an hour."
BOARDS_MESSAGE = "This plan has room for a few boards per workspace."

LIMITS = {
    "draw.image_bytes": Limit(IMAGE_BYTES, IMAGE_MESSAGE),
    "draw.import_bytes": Limit(IMPORT_BYTES, IMPORT_MESSAGE),
    "core.mcp_calls": Limit(MCP_CALLS, MCP_MESSAGE),
    "core.invalid_keys": Limit(INVALID_KEYS, INVALID_KEYS_MESSAGE),
    "core.login_failures": Limit(LOGIN_FAILURES, LOGIN_FAILURES_MESSAGE),
}
_LOCK = threading.Lock()


class Tight(QuotaPolicy):
    def __init__(self, settings: Any) -> None:
        self.file = Path(os.environ["STANDIN_QUOTAS"])
        self.limits = dict(LIMITS)
        if os.environ.get("STANDIN_API_REQUESTS"):
            requests = int(os.environ["STANDIN_API_REQUESTS"])
            self.limits["core.api_requests"] = Limit(requests, API_REQUESTS_MESSAGE)
        if os.environ.get("STANDIN_BOARDS"):
            message = os.environ.get("STANDIN_BOARDS_MESSAGE", BOARDS_MESSAGE) or None
            self.limits["draw.boards"] = Limit(int(os.environ["STANDIN_BOARDS"]), message)

    def limit(self, quota: Quota) -> Limit:
        asked = {
            "name": quota.name,
            "limit": quota.limit,
            "workspace_id": quota.workspace_id,
            "account_id": quota.account_id,
        }
        with _LOCK, self.file.open("a", encoding="utf-8") as out:
            out.write(json.dumps(asked) + "\n")
        return self.limits.get(quota.name, Limit(quota.limit))
