"""The events of ManyPens Draw (manypens.core.events): a board was created, renamed, or deleted,
its content changed, an image was uploaded."""

from manypens.core.events import EventType

# The actor is {kind, id, name} as in the events of the platform; board and image are objects.
BOARD_CREATED = EventType(
    "draw.board.created",
    1,
    ("actor", "workspace_id", "board"),
    "A board was created: empty, from an imported file, or as a copy of another board; board is "
    "{id, name}. A copy has copied_from, the ID of the board it was copied from; other boards do "
    "not have that field.",
    optional=("copied_from",),
)
BOARD_RENAMED = EventType(
    "draw.board.renamed",
    1,
    ("actor", "workspace_id", "board", "name_before"),
    "A board got another name; board is {id, name} with the new name, name_before the name it had.",
)
BOARD_DELETED = EventType(
    "draw.board.deleted",
    1,
    ("actor", "workspace_id", "board"),
    "A board was deleted, with its content, images, and read links; board is {id, name} with the "
    "name it had.",
)
BOARD_CONTENT_CHANGED = EventType(
    "draw.board.content_changed",
    1,
    ("workspace_id", "board"),
    "The elements of a board changed (drawn, changed, or deleted in the editor, by an MCP tool, or "
    "by an import into the board); board is {id, name}. Reported at most once per board within "
    "5 seconds, 5 seconds after the first change it reports: one event may stand for many "
    "changes, by several people and agents, so it names no actor. It holds no content of the "
    "board.",
)
IMAGE_UPLOADED = EventType(
    "draw.image.uploaded",
    1,
    ("actor", "workspace_id", "board_id", "image"),
    "An image was uploaded to a board; image is {id, mime_type, size, width, height}, with "
    "the size of the stored content in bytes.",
)

EVENT_TYPES = (BOARD_CREATED, BOARD_RENAMED, BOARD_DELETED, BOARD_CONTENT_CHANGED, IMAGE_UPLOADED)
