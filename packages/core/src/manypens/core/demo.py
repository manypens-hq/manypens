"""The demo workspace: one workspace of the instance that visitors open without an account, as
guests, and whose content goes back to a saved state at a regular interval.

An administrator makes a workspace the demo in the admin area (`PUT /api/admin/demo`; off by
default, at most one per instance, the row of manypens.core.models.DemoWorkspace), sets it up like
any other workspace, and saves its content as the start of the demo (`POST /api/admin/demo/seed`).
Every tool with a part in the demo (`Parts.demo`, manypens.core.registry.Demo) keeps a copy of its
content of the workspace in tables of its own; a tool without one is left as it is by every reset,
which the log says.

Visitors enter through the sign-in page or the address /demo, both only while a demo is set up
(`demo` in GET /api/session). Each entry (`POST /api/demo/enter`) makes a guest account of its
own: a made-up address no mail reaches, no password, a name like "Guest 4F2A", and the role guest
in the demo workspace only (manypens.core.permissions.GUEST_ACTIONS: see and edit the content). Its
session lasts `guest_session_hours`; the account goes with its last session, when it signs out or
when the removal of ended data finds its sessions ended (manypens.core.cleanup). A guest account
never appears in a list of accounts or members, cannot be added to another workspace, and cannot
sign in otherwise. Entries are limited per client address (`guest_entry_limit` in
`guest_entry_window_seconds`), and the requests of a guest to the API have a limit of their own
(`guest_api_rate_limit`, manypens.core.ratelimit). What else a guest may not do is refused where it
is done: no workspace of its own, no settings of an account, no OAuth consent, no uploads and
imports over GUEST_UPLOAD_MAX bytes (the tools check that), no member list.

The reset runs in the server (`running`): every RESET_CHECK_S it looks whether `reset_minutes` have
passed since the last reset (or the saving of the state), and then puts the saved state back
(`reset`): the tools hold the realtime channels of the workspace (`Demo.holding`; open editors load
the fresh state afterward), replace its content in one transaction, the search index of the
workspace is rebuilt, and the reset is logged and reported (core.demo.reset). Nothing outside the
workspace is touched; guest accounts and their sessions stay. An administrator can reset at once
(`POST /api/admin/demo/reset`). Without a saved state there is no reset.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session as DbSession
from starlette.concurrency import run_in_threadpool

from . import events, ratelimit
from .auth import (
    Db,
    account_json,
    current_session,
    error,
    require_admin,
    require_csrf,
    start_session,
)
from .models import (
    ACTOR_ACCOUNT,
    ACTOR_SYSTEM,
    Account,
    DemoWorkspace,
    Membership,
    Session,
    Workspace,
    utcnow,
)
from .permissions import Role
from .quotas import Limit
from .texts import DEFAULT_LANGUAGE, Language

if TYPE_CHECKING:
    from fastapi import FastAPI

    from .registry import Registry

log = logging.getLogger("manypens.demo")

router = APIRouter(prefix="/api")
admin_router = APIRouter(prefix="/api/admin/demo")
Admin = Annotated[Account, Depends(require_admin)]

# The interval of the reset in minutes: the default and its bounds (as the check of core_demo).
RESET_MINUTES_DEFAULT = 60
RESET_MINUTES_MIN = 15
RESET_MINUTES_MAX = 1440
# How often the server looks whether a reset is due (s): a reset comes at most this late.
RESET_CHECK_S = 30.0
# The largest file a guest may upload or import (bytes, decimal: 1 MB); the tools apply it.
GUEST_UPLOAD_MAX = 1_000_000
# The made-up addresses of the guest accounts: a domain reserved for invalid names (RFC 2606),
# which no mail reaches.
GUEST_DOMAIN = "guest.invalid"
# How long the stop of the application waits for a reset that is running (s), as the removal of
# ended data does (manypens.core.cleanup.STOP_WAIT_S).
STOP_WAIT_S = 0.3


def current(db: DbSession) -> DemoWorkspace | None:
    """The demo of the instance, None without one."""
    return db.get(DemoWorkspace, 1)


def demo_workspace_id(db: DbSession) -> uuid.UUID | None:
    demo = current(db)
    return None if demo is None else demo.workspace_id


def next_reset_at(demo: DemoWorkspace) -> datetime | None:
    """When the next reset is due: `reset_minutes` after the last one, or after the saving of the
    state if there was none since; None without a saved state."""
    if demo.seed_saved_at is None:
        return None
    since = max(demo.seed_saved_at, demo.last_reset_at or demo.seed_saved_at)
    return since + timedelta(minutes=demo.reset_minutes)


# --- Guests ---------------------------------------------------------------------------------------


def guest_limit(account: Account, limit: Limit) -> Limit:
    """The limit of an upload or an import for the account: for a guest at most GUEST_UPLOAD_MAX
    bytes, with the message of the limit it replaces."""
    if account.guest and limit.value > GUEST_UPLOAD_MAX:
        return Limit(GUEST_UPLOAD_MAX, limit.message)
    return limit


def guest_session_lifetime(request: Request) -> timedelta:
    return timedelta(hours=request.app.state.settings.guest_session_hours)


def new_guest(db: DbSession, workspace_id: uuid.UUID, language: str) -> Account:
    """A new guest account with the role guest in the workspace (not committed)."""
    tag = secrets.token_hex(2).upper()
    account = Account(
        email=f"guest-{secrets.token_hex(12)}@{GUEST_DOMAIN}",
        name=f"Guest {tag}",
        password_hash=None,
        language=language,
        guest=True,
    )
    db.add(account)
    db.flush()
    db.add(Membership(workspace_id=workspace_id, account_id=account.id, role=Role.GUEST))
    return account


def remove_guests(db: DbSession, ids: list[uuid.UUID] | None = None) -> list[uuid.UUID]:
    """Delete guest accounts with their sessions and memberships (not committed): those with these
    IDs, or every one (None). What they created stays without its creator (ON DELETE SET NULL).
    Returns the IDs of the accounts deleted."""
    query = select(Account.id).where(Account.guest.is_(True))
    if ids is not None:
        query = query.where(Account.id.in_(ids))
    found = list(db.scalars(query).all())
    for start in range(0, len(found), 500):
        chunk = found[start : start + 500]
        # Written out, so that it does not depend on the foreign keys of SQLite being on.
        db.execute(delete(Session).where(Session.account_id.in_(chunk)))
        db.execute(delete(Membership).where(Membership.account_id.in_(chunk)))
        db.execute(delete(Account).where(Account.id.in_(chunk)))
    return found


def remove_ended_guests(db: DbSession) -> list[uuid.UUID]:
    """Delete the guest accounts that have no session left (committed by the caller); their IDs. An
    entry makes the account and its session in one transaction, so no account is caught between
    them."""
    alive = select(Session.account_id).where(Session.account_id == Account.id).exists()
    ended = list(db.scalars(select(Account.id).where(Account.guest.is_(True), ~alive)).all())
    return remove_guests(db, ended) if ended else []


async def disconnect_guests(registry: Registry, ids: list[uuid.UUID]) -> None:
    """The guest accounts `ids` were deleted because their sessions ended: their realtime
    connections, still open in a tab, end at once and write nothing more."""
    for account_id in ids:
        try:
            await registry.disconnect_account(account_id)
        except Exception:
            log.exception("The connections of a removed guest could not be closed")


async def end_guests(registry: Registry, workspace_id: uuid.UUID, ids: list[uuid.UUID]) -> None:
    """The guest accounts `ids` were deleted: their realtime connections end at once."""
    for account_id in ids:
        try:
            await registry.role_changed(account_id, workspace_id, None)
        except Exception:
            log.exception("The connections of a removed guest could not be closed")


class EnterIn(BaseModel):
    language: Language = DEFAULT_LANGUAGE  # the web client sends its interface language


@router.post("/demo/enter", dependencies=[Depends(require_csrf)])
def enter(body: EnterIn, request: Request, response: Response, db: Db) -> dict:
    """Enter the demo workspace as a guest: a new guest account with its session (cookie as for a
    sign-in). A guest who is in already keeps its session. 404 demo_unavailable without a demo; 409
    signed_in for a signed-in person, who would lose the own session; 429 above the limit of entries
    per client address. Answers the account, the CSRF token, and the workspace."""
    sess = current_session(request, db)
    account = db.get(Account, sess.account_id) if sess is not None else None
    demo = current(db)
    if demo is None:
        raise error(404, "demo_unavailable")
    if account is not None and not account.disabled:
        if not account.guest:
            raise error(409, "signed_in")
        if db.get(Membership, (demo.workspace_id, account.id)) is not None:
            return {
                "account": account_json(account),
                "csrfToken": sess.csrf_token,
                "workspaceId": str(demo.workspace_id),
            }
    limiter = request.app.state.limits.guest_entry
    if retry := limiter.hit(ratelimit.client_key(ratelimit.client_ip(request.scope))):
        raise ratelimit.too_many(retry, limiter.rule.message)
    account = new_guest(db, demo.workspace_id, body.language)
    new = start_session(request, response, db, account, guest_session_lifetime(request))
    db.commit()
    return {
        "account": account_json(account),
        "csrfToken": new.csrf_token,
        "workspaceId": str(demo.workspace_id),
    }


# --- The administration area ----------------------------------------------------------------------


def demo_json(db: DbSession, registry: Registry, demo: DemoWorkspace | None) -> dict[str, Any]:
    """The demo for the admin area: its workspace, the interval, the times of the saved state and of
    the last and the next reset, the number of guests with a session, and which tools take part in
    the reset (`tools`) and which do not (`untouched`)."""
    taking, untouched = registry.demo_tools()
    if demo is None:
        return {"demo": None, "tools": taking, "untouched": untouched}
    workspace = db.get(Workspace, demo.workspace_id)
    guests = db.scalar(
        select(func.count(func.distinct(Session.account_id)))
        .join(Account, Account.id == Session.account_id)
        .where(Account.guest.is_(True), Session.expires_at > utcnow())
    )
    upcoming = next_reset_at(demo)
    return {
        "demo": {
            "workspaceId": str(demo.workspace_id),
            "workspaceName": workspace.name if workspace is not None else None,
            "resetMinutes": demo.reset_minutes,
            "seedSavedAt": demo.seed_saved_at.isoformat() if demo.seed_saved_at else None,
            "lastResetAt": demo.last_reset_at.isoformat() if demo.last_reset_at else None,
            "nextResetAt": upcoming.isoformat() if upcoming else None,
            "guests": guests or 0,
        },
        "tools": taking,
        "untouched": untouched,
    }


@admin_router.get("")
def get_demo(request: Request, db: Db, admin: Admin) -> dict:
    return demo_json(db, request.app.state.registry, current(db))


class DemoIn(BaseModel):
    workspaceId: uuid.UUID
    resetMinutes: Annotated[int, Field(ge=RESET_MINUTES_MIN, le=RESET_MINUTES_MAX)] = (
        RESET_MINUTES_DEFAULT
    )


def _workspace_ref(db: DbSession, workspace_id: uuid.UUID) -> dict:
    ws = db.get(Workspace, workspace_id)
    return events.ref(workspace_id, ws.name if ws is not None else None)


@admin_router.put("", dependencies=[Depends(require_csrf)])
async def set_demo(body: DemoIn, request: Request, db: Db, admin: Admin) -> dict:
    """Make the workspace the demo, or change the interval of the demo. Another workspace that was
    the demo before stops being it: its guests and saved state go (the workspace and its content
    stay)."""
    registry: Registry = request.app.state.registry

    def store() -> tuple[bool, uuid.UUID | None, list[uuid.UUID], dict]:
        if db.get(Workspace, body.workspaceId) is None:
            raise error(404, "not_found")
        demo = db.scalar(select(DemoWorkspace).where(DemoWorkspace.id == 1).with_for_update())
        before, removed = None, []
        if demo is not None and demo.workspace_id != body.workspaceId:
            before = demo.workspace_id
            removed = remove_guests(db)
            registry.forget_demo(db, before)
            db.delete(demo)
            db.flush()
            demo = None
        new = demo is None
        if demo is None:
            demo = DemoWorkspace(id=1, workspace_id=body.workspaceId)
            db.add(demo)
        demo.reset_minutes = body.resetMinutes
        db.commit()
        return new, before, removed, _workspace_ref(db, body.workspaceId)

    new, before, removed, workspace = await run_in_threadpool(store)
    if before is not None:
        await end_guests(registry, before, removed)
    await request.app.state.events.emitter("core").publish(
        events.DEMO_SET,
        actor=events.actor(ACTOR_ACCOUNT, admin.id, admin.name),
        workspace=workspace,
        reset_minutes=body.resetMinutes,
        new=new,
    )
    return await run_in_threadpool(lambda: demo_json(db, registry, current(db)))


@admin_router.delete("", dependencies=[Depends(require_csrf)])
async def end_demo(request: Request, db: Db, admin: Admin) -> dict:
    """End the demo: its guests with their sessions and its saved state go; the workspace and its
    content stay as they are."""
    registry: Registry = request.app.state.registry

    def store() -> tuple[uuid.UUID, list[uuid.UUID], dict] | None:
        demo = db.scalar(select(DemoWorkspace).where(DemoWorkspace.id == 1).with_for_update())
        if demo is None:
            return None
        workspace_id = demo.workspace_id
        removed = remove_guests(db)
        registry.forget_demo(db, workspace_id)
        db.delete(demo)
        db.commit()
        return workspace_id, removed, _workspace_ref(db, workspace_id)

    ended = await run_in_threadpool(store)
    if ended is not None:
        workspace_id, removed, workspace = ended
        await end_guests(registry, workspace_id, removed)
        await request.app.state.events.emitter("core").publish(
            events.DEMO_ENDED,
            actor=events.actor(ACTOR_ACCOUNT, admin.id, admin.name),
            workspace=workspace,
            removed_guests=len(removed),
        )
    return await run_in_threadpool(lambda: demo_json(db, registry, None))


@admin_router.post("/seed", dependencies=[Depends(require_csrf)])
async def save_seed(request: Request, db: Db, admin: Admin) -> dict:
    """Save the current content of the demo workspace as the state every reset puts back."""
    registry: Registry = request.app.state.registry

    def store() -> tuple[dict, list[str]]:
        demo = db.scalar(select(DemoWorkspace).where(DemoWorkspace.id == 1).with_for_update())
        if demo is None:
            raise error(404, "demo_unavailable")
        saved = registry.save_demo(db, demo.workspace_id)
        demo.seed_saved_at = utcnow()
        db.commit()
        return _workspace_ref(db, demo.workspace_id), saved

    workspace, saved = await run_in_threadpool(store)
    log.info("The state of the demo workspace was saved (tools: %s)", ", ".join(saved) or "none")
    await request.app.state.events.emitter("core").publish(
        events.DEMO_SEED_SAVED,
        actor=events.actor(ACTOR_ACCOUNT, admin.id, admin.name),
        workspace=workspace,
        tools=saved,
    )
    return await run_in_threadpool(lambda: demo_json(db, registry, current(db)))


@admin_router.post("/reset", dependencies=[Depends(require_csrf)])
async def reset_now(request: Request, db: Db, admin: Admin) -> dict:
    """Put the saved state back now; 404 demo_unavailable without a demo, 409 no_seed without a
    saved state."""
    done = await reset(request.app, events.actor(ACTOR_ACCOUNT, admin.id, admin.name))
    if done == "none":
        raise error(404, "demo_unavailable")
    if done == "no_seed":
        raise error(409, "no_seed")
    return await run_in_threadpool(lambda: demo_json(db, request.app.state.registry, current(db)))


# --- The reset ------------------------------------------------------------------------------------


def _lock(app: FastAPI) -> asyncio.Lock:
    """One reset at a time in the application, whether due or asked for."""
    lock = getattr(app.state, "demo_lock", None)
    if lock is None:
        lock = app.state.demo_lock = asyncio.Lock()
    return lock


async def reset(app: FastAPI, actor: dict, *, due_only: bool = False) -> str:
    """Put the saved state of the demo back: "done", or why not: "none" (no demo), "no_seed" (no
    saved state), "not_due" (with `due_only`, before the next reset is due)."""
    registry: Registry = app.state.registry
    sessionmaker = app.state.sessionmaker
    async with _lock(app):

        def find() -> tuple[str, uuid.UUID | None]:
            with sessionmaker() as db:
                demo = current(db)
                if demo is None:
                    return "none", None
                if demo.seed_saved_at is None:
                    return "no_seed", None
                upcoming = next_reset_at(demo)
                if due_only and upcoming is not None and upcoming > utcnow():
                    return "not_due", None
                return "due", demo.workspace_id

        state, workspace_id = await run_in_threadpool(find)
        if workspace_id is None:
            return state

        def restore() -> tuple[dict, list[str]] | None:
            with sessionmaker() as db:
                demo = db.scalar(
                    select(DemoWorkspace).where(DemoWorkspace.id == 1).with_for_update()
                )
                if demo is None or demo.workspace_id != workspace_id:
                    return None  # ended or moved meanwhile
                restored = registry.restore_demo(db, workspace_id)
                demo.last_reset_at = utcnow()
                db.commit()
                return _workspace_ref(db, workspace_id), restored

        async with registry.holding_demo(workspace_id):
            result = await run_in_threadpool(restore)
        if result is None:
            return "none"
        workspace, restored = result
        app.state.search.rebuild(workspace_id=workspace_id)
        _, untouched = registry.demo_tools()
        log.info(
            "The demo workspace %s was reset (tools: %s%s)",
            workspace_id,
            ", ".join(restored) or "none",
            f"; left as they are: {', '.join(untouched)}" if untouched else "",
        )
        await app.state.events.emitter("core").publish(
            events.DEMO_RESET, actor=actor, workspace=workspace, tools=restored
        )
        return "done"


async def _every_interval(app: FastAPI, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await reset(app, events.actor(ACTOR_SYSTEM, None, "system"), due_only=True)
        except Exception:
            # A failed reset (a database that is briefly unreachable) is tried again at the next
            # check
            log.exception("Resetting the demo workspace failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), RESET_CHECK_S)


@contextlib.asynccontextmanager
async def running(app: FastAPI) -> AsyncIterator[None]:
    """The check for a due reset every RESET_CHECK_S, while the application runs. At the stop a
    reset that is running is waited for (at most STOP_WAIT_S), as the removal of ended data is
    (manypens.core.cleanup.running)."""
    stop = asyncio.Event()
    task = asyncio.create_task(_every_interval(app, stop), name="demo-reset")
    try:
        yield
    finally:
        stop.set()
        try:
            await asyncio.wait_for(asyncio.shield(task), STOP_WAIT_S)
        except TimeoutError:
            pass
        finally:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task


def install(app: FastAPI) -> None:
    app.include_router(router)
    app.include_router(admin_router)
