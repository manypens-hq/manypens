"""The JSON body of the routes whose largest legitimate body is above half the limit of the platform
(64 KiB for every request): long texts (a task description of 20,000 characters, a goal or a
message of 4,000) and long lists of tasks.

JSON writes a character at its longest as 12 bytes (a character outside the BMP as two escapes), so
a description of 20,000 characters can take 240 KB. These routes read their body themselves, after
the session and the CSRF token are checked, with a limit of their own that is at least twice their
largest legitimate body (`tests/test_body_limit.py` checks this for every route). A larger body is
refused with 413 `body_too_large` and the limit, unread.
"""

from __future__ import annotations

import email.message
import json
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ValidationError

from manypens.extensions import CurrentAccount, allow_body

KIB = 1024

# A project: a name of 100 and a description of 4,000 characters (at most 49 KB)
PROJECT_BODY_BYTES = 128 * KIB
# A task: a title of 200, a description of 20,000, notes for the worker of 4,000, a branch of 200,
# and a link of 2,048 characters (at most 318 KB)
TASK_BODY_BYTES = 1024 * KIB
# A mission: a title of 200, a goal of 4,000, notes for the worker of 4,000, a branch of 200, and a
# link of 2,048 characters, or a new one with up to 1,000 tasks (at most 126 KB)
MISSION_BODY_BYTES = 256 * KIB
# Up to 1,000 tasks moved into a mission or out of it (at most 40 KB)
ASSIGNMENT_BODY_BYTES = 128 * KIB
# An answer or a message of 4,000 characters (at most 49 KB)
TEXT_BODY_BYTES = 128 * KIB


def is_json(content_type: str) -> bool:
    """Whether a Content-Type declares JSON: application/json or application/<anything>+json,
    with or without parameters (the types FastAPI parses as JSON)."""
    message = email.message.Message()
    message["content-type"] = content_type
    subtype = message.get_content_subtype()
    return (
        bool(content_type)
        and message.get_content_maintype() == "application"
        and (subtype == "json" or subtype.endswith("+json"))
    )


def json_body[Model: BaseModel](model: type[Model], limit: int) -> Callable[..., Awaitable[Model]]:
    """A dependency that gives the body of the request as `model`, read once the account is signed
    in (the CSRF token is a dependency of the route, checked before), at most `limit` bytes. A body
    that is not declared as JSON, is not valid JSON, or does not fit the model is refused with 422,
    as FastAPI refuses it."""

    async def read(request: Request, me: CurrentAccount) -> Model:
        allow_body(request, limit)
        raw = await request.body()
        if not raw:
            raise RequestValidationError(
                [{"type": "missing", "loc": ("body",), "msg": "Field required", "input": None}]
            )
        if not is_json(request.headers.get("content-type", "")):
            # Not declared as JSON (or not declared at all): FastAPI validates the bytes
            # themselves, which no model accepts
            data: Any = raw
        else:
            try:
                data = json.loads(raw)
            except (ValueError, RecursionError) as exc:
                # The same error as FastAPI's: the position where the JSON breaks off, if known
                where = (exc.pos,) if isinstance(exc, json.JSONDecodeError) else ()
                raise RequestValidationError(
                    [
                        {
                            "type": "json_invalid",
                            "loc": ("body", *where),
                            "msg": "JSON decode error",
                            "input": {},
                        }
                    ]
                ) from exc
        try:
            return model.model_validate(data)
        except ValidationError as exc:
            raise RequestValidationError(
                [{**e, "loc": ("body", *e["loc"])} for e in exc.errors(include_url=False)]
            ) from exc

    return read
