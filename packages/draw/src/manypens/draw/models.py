"""Data model of the whiteboard: boards and their content, folders of boards, images, read links,
previews, the settings of the whiteboard per workspace and per board, the suggestions of agents, and
the saved state of the demo workspace.
Like every table of a tool, its tables start with the name of the tool (draw_)."""

import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, ForeignKey, Integer, LargeBinary, String, false, func
from sqlalchemy.orm import Mapped, mapped_column

from manypens.core.db import Base
from manypens.core.models import ROW_ID, UTCDateTime, utcnow


class Folder(Base):
    """A folder of boards in a workspace: one level, no folder in a folder. A board is in at most
    one folder (Board.folder_id); deleting a folder keeps its boards, which are then in none (ON
    DELETE SET NULL). Its name follows the rule of board names and is unique in the workspace,
    regardless of case (manypens.draw.folders)."""

    __tablename__ = "draw_folders"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(100))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )


class Board(Base):
    __tablename__ = "draw_boards"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(100))
    # The folder the board is in; None: in none
    folder_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("draw_folders.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )


class BoardUpdate(Base):
    """Content of a board as a sequence of Yjs updates; compaction replaces them with a single
    snapshot."""

    __tablename__ = "draw_board_updates"
    # SQLAlchemy reads it from the class
    __table_args__ = {"sqlite_autoincrement": True}  # noqa: RUF012

    id: Mapped[int] = mapped_column(ROW_ID, primary_key=True, autoincrement=True)
    board_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("draw_boards.id", ondelete="CASCADE"), index=True
    )
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )


class Image(Base):
    """Checked and re-encoded image. id is the SHA-256 of the stored content; the file is in
    data_dir/images/."""

    __tablename__ = "draw_images"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    mime_type: Mapped[str] = mapped_column(String(20))
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    size: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )


class BoardImage(Base):
    """An image is visible to the members of the boards it was uploaded to."""

    __tablename__ = "draw_board_images"

    board_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("draw_boards.id", ondelete="CASCADE"), primary_key=True
    )
    image_id: Mapped[str] = mapped_column(
        ForeignKey("draw_images.id", ondelete="CASCADE"), primary_key=True
    )


class ReadLink(Base):
    """Read link of a board: live read-only access without an account. The link holds the token;
    only its SHA-256 and its first characters (for recognizing it) are stored here. A link is
    revoked when revoked_at is set; existing connections end immediately. A link with expires_at
    ends at that time as if it were revoked then. A link with password_hash (Argon2id, as for
    account passwords) opens only with its password. Links without either are valid until they are
    revoked."""

    __tablename__ = "draw_read_links"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    board_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("draw_boards.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    prefix: Mapped[str] = mapped_column(String(8))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # A link an agent created over MCP: the name of the agent (or of the access key) at that time.
    created_via: Mapped[str | None] = mapped_column(String(100), nullable=True)


class BoardPreview(Base):
    """The preview of a board (manypens.draw.previews): one small PNG per board and the updatedAt of
    the board it was drawn from (`drawn_from`). `state` is "ok" with the PNG, or "empty" or
    "too_large" without one: a board without elements, or one whose drawing ran out of time or
    failed (until the board changes). The row goes with its board (ON DELETE CASCADE), and with that
    with the workspace of the board."""

    __tablename__ = "draw_board_previews"

    board_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("draw_boards.id", ondelete="CASCADE"), primary_key=True
    )
    drawn_from: Mapped[datetime] = mapped_column(UTCDateTime())
    state: Mapped[str] = mapped_column(String(16))
    png: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )


class WorkspaceSettings(Base):
    """The settings of the whiteboard for a workspace, set by its owners. `agents_read_links`:
    agents may create, list, and revoke read links over MCP (off by default). `agents_suggest`:
    changes of agents to the elements of a board become suggestions that people accept or reject
    (manypens.draw.suggestions; off by default, a board may override it, BoardSettings). A workspace
    without a row has the defaults."""

    __tablename__ = "draw_workspace_settings"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    agents_read_links: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    agents_suggest: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )


class BoardSettings(Base):
    """The settings of a board, set by its editors. `suggestions`: True or False overrides the
    suggestion mode of the workspace (WorkspaceSettings.agents_suggest) for this board, None follows
    it. A board without a row follows the workspace. The row goes with its board."""

    __tablename__ = "draw_board_settings"

    board_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("draw_boards.id", ondelete="CASCADE"), primary_key=True
    )
    suggestions: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )


class Suggestion(Base):
    """A change of an agent to the elements of a board that waits for a person
    (manypens.draw.suggestions): made over MCP while the suggestion mode is on, instead of being
    applied. `changes` is a list of {op, id, before, after}: per element its state before the change
    and after it, each as stored in the board (null: the element does not exist then); `op` is
    create, update, or delete. `status` is open until a person accepts or rejects it or the agent
    withdraws it.

    Who made it: the access key and the agent it acted as, with their names at that time. No
    foreign key to either, so that the suggestion outlives them (as the action log does). The row
    goes with its board."""

    __tablename__ = "draw_suggestions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    board_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("draw_boards.id", ondelete="CASCADE"), index=True
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    key_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    key_name: Mapped[str] = mapped_column(String(100))
    agent_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    agent_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    agent_color: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # The MCP tool that made it and the short note of the agent
    tool: Mapped[str] = mapped_column(String(40))
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    changes: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, server_default=func.now()
    )
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    decided_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )


class DemoFolder(Base):
    """A folder of the saved state of the demo workspace (manypens.draw.demo), with the ID of the
    folder it was saved from: a reset puts the folder back under that ID."""

    __tablename__ = "draw_demo_folders"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(100))


class DemoBoard(Base):
    """A board of the saved state of the demo workspace (manypens.draw.demo): its ID (a reset puts
    the board back under it, so that its address stays valid), name, folder (a DemoFolder), and
    content as one Yjs update."""

    __tablename__ = "draw_demo_boards"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(100))
    folder_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    data: Mapped[bytes] = mapped_column(LargeBinary)


class DemoImage(Base):
    """An image a board of the saved state shows: the removal of unused images keeps it
    (manypens.draw.unused), so that a reset can show it again."""

    __tablename__ = "draw_demo_images"

    board_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("draw_demo_boards.id", ondelete="CASCADE"), primary_key=True
    )
    image_id: Mapped[str] = mapped_column(
        ForeignKey("draw_images.id", ondelete="CASCADE"), primary_key=True, index=True
    )
