"""Quotas: how much people may store or do, decided by the quota policy of the application
(app.state.quotas).

The platform and its tools ask the policy for a limit where they apply it, with the built-in value,
the workspace, and the account it is about (`Quota`); the policy answers with the limit and, if it
likes, the message people get when they reach it (`Limit`). The built-in policy (`config`) answers
with the built-in value: the settings of the configuration for the limits of the platform, the
values of the tool for those of a tool. Another policy comes from an entry point `quota.<name>` and
is chosen with the setting `quota` (manypens.core.providers).

The quotas of the platform, asked once when the application starts (without workspace and account):

- `core.login_failures`: failed sign-ins per account and address within the window
  (login_max_failures),
- `core.api_requests`: API requests per account within the window (api_rate_limit),
- `core.guest_api_requests`: API requests per guest of the demo workspace within the same window
  (guest_api_rate_limit),
- `core.guest_entries`: new guests of the demo workspace per client address within the window
  (guest_entry_limit),
- `core.mcp_calls`: MCP calls per access key within the window (mcp_rate_limit),
- `core.invalid_keys`: requests with an invalid access key per address within the window
  (invalid_key_max); a request with a valid key is not held back by it,
- `core.reset_requests`: requests for a password reset link per email address within the window
  (reset_request_max),
- `core.oauth_registrations`: registrations of OAuth clients per client address within the window
  (oauth_register_max),
- `core.oauth_token_requests`: failed requests to the OAuth token and revocation endpoints per
  client address within the window, and authorization requests, counted on their own
  (oauth_token_max).

And per call: `core.agents_by_agents`, the agents that agents create in a workspace over MCP
(manypens.core.agents.AGENTS_BY_AGENTS).

A tool names its quotas with its name in front (ManyPens Draw: `draw.image_bytes`, the size of an
uploaded image; `draw.import_bytes`, the size of an imported file (import_max_bytes);
`draw.import_document_bytes`, the size of an imported file without the data of its embedded images
(import_document_max_bytes); `draw.boards`, the number of boards in a workspace, without a limit
built in; `draw.open_suggestions_per_board` and `draw.open_suggestions_per_key`, the open
suggestions of agents per board and per access key, manypens.draw.suggestions).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

if TYPE_CHECKING:
    from .config import Settings


@dataclass(frozen=True)
class Quota:
    """A limit that is asked for: its name (with the name of its tool in front), its built-in value,
    and the workspace and account it is about (IDs as text, None where it is not about one)."""

    name: str
    limit: int
    workspace_id: str | None = None
    account_id: str | None = None


@dataclass(frozen=True)
class Limit:
    """The answer of a policy: the limit (a whole number from 0 on), and the message people get when
    they reach it (None: the built-in message of the platform or the tool)."""

    value: int
    message: str | None = None


class QuotaPolicy(ABC):
    """Decides the limits. `limit` runs in a thread of the thread pool when the platform or a tool
    applies a limit (the quotas of the platform once at the start)."""

    @abstractmethod
    def limit(self, quota: Quota) -> Limit: ...


class ConfiguredQuotas(QuotaPolicy):
    """The built-in policy: the built-in values (from the configuration and the tools), with their
    own messages."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings

    def limit(self, quota: Quota) -> Limit:
        return Limit(quota.limit)


class QuotaError(TypeError):
    """A policy answered with something that is not a Limit."""


class Quotas:
    """The quota policy of an application, with the answers checked (app.state.quotas)."""

    def __init__(self, policy: QuotaPolicy) -> None:
        self.policy = policy

    def limit(
        self,
        name: str,
        limit: int,
        *,
        workspace_id: object | None = None,
        account_id: object | None = None,
    ) -> Limit:
        """The limit `name` (built-in value `limit`) for the workspace and the account. Raises
        QuotaError if the policy answers with something else than a Limit with a whole number from 0
        on and a text or None."""
        quota = Quota(
            name,
            limit,
            None if workspace_id is None else str(workspace_id),
            None if account_id is None else str(account_id),
        )
        found = self.policy.limit(quota)
        if (
            not isinstance(found, Limit)
            or type(found.value) is not int
            or found.value < 0
            or not (found.message is None or isinstance(found.message, str))
        ):
            raise QuotaError(
                f"The quota policy {type(self.policy).__name__} answered {found!r} for the quota "
                f"{name}, not a Limit with a whole number from 0 on"
            )
        return found


def exceeded(status: int, detail: dict[str, Any], limit: Limit) -> HTTPException:
    """The answer when a limit is reached: the error of the platform or the tool (`detail` with its
    code), and the message of the policy as `message` if it has one."""
    return HTTPException(
        status_code=status, detail={**detail, "message": limit.message} if limit.message else detail
    )
