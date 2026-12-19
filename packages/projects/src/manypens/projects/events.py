"""The events of ManyPens Projects (manypens.extensions.Event): a person created, changed, or
deleted a project, a run reported on its work or asked a question, a person or the main session
answered a question or it went to people, a person or the main session sent a message to a mission
or a task, the main session or a person changed the plan of a project (closing and opening missions
and tasks included), and a person or the main session moved a task to another project.

The actor is {kind, id, name} as in the events of the platform (an access key for the reports and
questions of runs and the messages of the main session, an account for answers and the messages of
people); the project, the context (a mission or a task, named by its readable ID and title), the
question, and the message are {id, name}. No event holds the text of a report, a question, an
answer, or a message."""

from manypens.extensions import EventType

REPORT_CREATED = EventType(
    "projects.report.created",
    1,
    ("actor", "workspace_id", "project", "context", "run_id", "report_id", "kind"),
    "A run reported on its context or on a task of its mission: kind is start, progress, "
    "blocker, resume, or done (which closes nothing).",
)

QUESTION_ASKED = EventType(
    "projects.question.asked",
    1,
    ("actor", "workspace_id", "project", "context", "run_id", "question", "options"),
    "A run asked the people of the project a question about its context or a task of its "
    "mission; options is the number of answers it suggests.",
)

QUESTION_ANSWERED = EventType(
    "projects.question.answered",
    1,
    ("actor", "workspace_id", "project", "context", "question"),
    "A person or the main session answered a question of a run (the actor tells which: an "
    "account or the access key of the main session).",
)

QUESTION_ESCALATED = EventType(
    "projects.question.escalated",
    1,
    ("actor", "workspace_id", "project", "context", "question"),
    "The main session handed a question on to people. A question that goes to people because no "
    "manager access may answer it, or because the main session left it unanswered for 20 minutes, "
    "has no event of its own.",
)

MESSAGE_SENT = EventType(
    "projects.message.sent",
    1,
    ("actor", "workspace_id", "project", "context", "message"),
    "A person in the dashboard or the main session with its manager access sent a message to "
    "the runs of a mission or a task.",
)

PROJECT_CREATED = EventType(
    "projects.project.created",
    1,
    ("actor", "workspace_id", "project"),
    "A person created a project in the dashboard.",
)

PROJECT_UPDATED = EventType(
    "projects.project.updated",
    1,
    ("actor", "workspace_id", "project", "changed"),
    "A person changed a project in the dashboard: changed lists what (name, description); project "
    "names it with its new name.",
)

PROJECT_DELETED = EventType(
    "projects.project.deleted",
    1,
    ("actor", "workspace_id", "project"),
    "An owner deleted a project with its missions and tasks; project names it with the name it "
    "had.",
)

PLAN_CHANGED = EventType(
    "projects.plan.changed",
    1,
    ("actor", "workspace_id", "project", "change", "context", "tasks"),
    "The main session with its manager access, or a person in the dashboard, changed the plan of "
    "a project (the actor tells which: the access key of the main session or an account): change "
    "is mission_created, mission_changed, task_created, task_changed, task_assigned, task_removed, "
    "released, withdrawn, mission_closed, mission_reopened, task_closed, or task_reopened; "
    "context is the mission or task created, changed, closed, or opened again, the mission tasks "
    "joined or left, or the context released or withdrawn; tasks is the number of tasks that "
    "moved (0 for the other changes).",
)

TASK_MOVED = EventType(
    "projects.task.moved",
    1,
    ("actor", "workspace_id", "project", "from_project", "context"),
    "A person in the dashboard or the main session with its manager access moved a task to "
    "another project of the workspace: project is where it went, from_project where it came "
    "from; the task keeps its readable ID and its history.",
)

EVENT_TYPES = (
    PROJECT_CREATED,
    PROJECT_UPDATED,
    PROJECT_DELETED,
    REPORT_CREATED,
    QUESTION_ASKED,
    QUESTION_ANSWERED,
    QUESTION_ESCALATED,
    MESSAGE_SENT,
    PLAN_CHANGED,
    TASK_MOVED,
)
