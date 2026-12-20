"""The events of ManyPens Draw (manypens.core.events): a board was created, renamed, deleted, or
moved into another folder, its content changed, a folder of boards was created, renamed, or
deleted, an image was uploaded, a suggestion of an agent was made, accepted, rejected, or
withdrawn."""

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

BOARD_MOVED = EventType(
    "draw.board.moved",
    1,
    ("actor", "workspace_id", "board", "folder", "folder_before"),
    "A board was moved into another folder; board is {id, name}, folder the folder it is in now "
    "and folder_before the one it was in, each {id, name}, or null for no folder.",
)
FOLDER_CREATED = EventType(
    "draw.folder.created",
    1,
    ("actor", "workspace_id", "folder"),
    "A folder of boards was created; folder is {id, name}.",
)
FOLDER_RENAMED = EventType(
    "draw.folder.renamed",
    1,
    ("actor", "workspace_id", "folder", "name_before"),
    "A folder of boards got another name; folder is {id, name} with the new name, name_before the "
    "name it had.",
)
FOLDER_DELETED = EventType(
    "draw.folder.deleted",
    1,
    ("actor", "workspace_id", "folder", "boards"),
    "A folder of boards was deleted; folder is {id, name} with the name it had, boards the number "
    "of boards that were in it. Its boards stay, in no folder.",
)

_SUGGESTION = (
    "board is {id, name}; suggestion is {id, author, counts}: author the agent that made it (or "
    "the access key that acted without one) as {id, name}, counts how many elements it creates, "
    "changes, and deletes as {create, update, delete}. It holds no content of the board."
)
SUGGESTION_CREATED = EventType(
    "draw.suggestion.created",
    1,
    ("actor", "workspace_id", "board", "suggestion"),
    "An agent suggested a change of the elements of a board (suggestion mode) instead of making "
    "it; the actor is its access key. " + _SUGGESTION,
)
SUGGESTION_ACCEPTED = EventType(
    "draw.suggestion.accepted",
    1,
    ("actor", "workspace_id", "board", "suggestion"),
    "A person accepted a suggestion and with that applied it to the board. " + _SUGGESTION,
)
SUGGESTION_REJECTED = EventType(
    "draw.suggestion.rejected",
    1,
    ("actor", "workspace_id", "board", "suggestion"),
    "A person rejected a suggestion; the board stays as it is. " + _SUGGESTION,
)
SUGGESTION_WITHDRAWN = EventType(
    "draw.suggestion.withdrawn",
    1,
    ("actor", "workspace_id", "board", "suggestion"),
    "The agent that made a suggestion withdrew it; the actor is its access key. " + _SUGGESTION,
)

EVENT_TYPES = (
    BOARD_CREATED,
    BOARD_RENAMED,
    BOARD_DELETED,
    BOARD_MOVED,
    BOARD_CONTENT_CHANGED,
    FOLDER_CREATED,
    FOLDER_RENAMED,
    FOLDER_DELETED,
    IMAGE_UPLOADED,
    SUGGESTION_CREATED,
    SUGGESTION_ACCEPTED,
    SUGGESTION_REJECTED,
    SUGGESTION_WITHDRAWN,
)
