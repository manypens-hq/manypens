"""The start prompt with the assignment of its context: the general part, then the title, the
description or goal (shortened when long), the open tasks of a mission, and the notes for the
worker. The server puts it together for the main session (projects_start_prompt) and for the button
of the dashboard (REST) alike; neither carries a token or a key.

Through the SDK client against a running server, in the scene of test_access (M-1 "Launch" with
T-1 and T-2, T-3 "Choose the colors" without a mission)."""

from __future__ import annotations

from typing import Any

import pytest

from manypens.projects import start_prompt
from manypens.projects.mcp_tools import KEEP_OUT_OF_TEXT, NOTES_REFUSED, PROMPT_REFUSED
from projects.support import LiveClient
from projects.test_access import Scene, make_scene, start
from projects.test_planning import (
    dashboard_prompt,
    general_part,
    item_id,
    let_plan,
    locale_text,
    plan_state,
    planned,
)

# Something shaped like an access key of the platform and like an access token of a connection.
KEY = "mp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0U1v"
ACCESS_TOKEN = "mpa_" + "Z9y8X7w6V5u4T3s2R1q0P9o8N7m6L5k4J3i2H1g0F9e"


@pytest.fixture
def scene(live: LiveClient) -> Scene:
    return make_scene(live)


def change(scene: Scene, ref: str, **body: Any) -> Any:
    kind = "missions" if ref.startswith("M-") else "tasks"
    return scene.owner.patch(f"/api/projects/{kind}/{item_id(scene, ref)}", body)


def prompt_of(scene: Scene, ref: str, language: str = "en") -> Any:
    kind = "missions" if ref.startswith("M-") else "tasks"
    return scene.owner.get(
        f"/api/projects/{kind}/{item_id(scene, ref)}/start-prompt?language={language}"
    )


def test_a_task_prompt_carries_its_title_description_and_notes(scene: Scene) -> None:
    assert change(scene, "T-3", description="Pick **two** colors.").status_code == 200
    assert change(scene, "T-3", workerNotes="Branch feat/colors.\nNo new fonts.").status_code == 200
    english = dashboard_prompt(scene, "en", "T-3")
    assert english == "\n\n".join(
        [
            general_part("en", "T-3", scene.worker.handle),
            "**Assignment \u2013 T-3: Choose the colors**",
            "Pick **two** colors.",
            "**Notes for the worker**\nBranch feat/colors.\nNo new fonts.",
        ]
    )
    german = dashboard_prompt(scene, "de", "T-3")
    assert german == "\n\n".join(
        [
            general_part("de", "T-3", scene.worker.handle),
            locale_text("de", "prompt.assignment").format(ref="T-3", title="Choose the colors"),
            "Pick **two** colors.",
            locale_text("de", "prompt.notes") + "\nBranch feat/colors.\nNo new fonts.",
        ]
    )
    # The main session gets the same text, in both languages.
    let_plan(scene)
    assert planned(scene.manager, "projects_start_prompt", {"context": "T-3"})["prompt"] == english
    given = planned(scene.manager, "projects_start_prompt", {"context": "T-3", "language": "de"})
    assert given["prompt"] == german


def test_without_description_and_notes_only_the_title_follows(scene: Scene) -> None:
    assert dashboard_prompt(scene, "en", "T-3") == "\n\n".join(
        [
            general_part("en", "T-3", scene.worker.handle),
            "**Assignment \u2013 T-3: Choose the colors**",
        ]
    )


def test_a_mission_prompt_lists_its_open_tasks(scene: Scene) -> None:
    assert change(scene, "M-1", goal="Live by *Friday*.").status_code == 200
    assert dashboard_prompt(scene, "en", "M-1") == "\n\n".join(
        [
            general_part("en", "M-1", scene.worker.handle),
            "**Assignment \u2013 M-1: Launch**",
            "Live by *Friday*.",
            "Open tasks of the mission:\n- T-1 Write the start page\n- T-2 Write the price page",
        ]
    )
    # A task that is done is not listed; a task without a mission is never.
    assert change(scene, "T-2", state="done").status_code == 200
    assert dashboard_prompt(scene, "de", "M-1").endswith(
        locale_text("de", "prompt.openTasks") + "\n- T-1 Write the start page"
    )
    # Once every task is done, no list.
    assert change(scene, "T-1", state="done").status_code == 200
    assert "Open tasks" not in dashboard_prompt(scene, "en", "M-1")


def test_many_open_tasks_are_counted(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(start_prompt, "TASKS_SHOWN", 1)
    assert dashboard_prompt(scene, "en", "M-1").endswith(
        "Open tasks of the mission:\n- T-1 Write the start page\n"
        "\u2026 and 1 more (see `projects_context`)."
    )
    assert dashboard_prompt(scene, "de", "M-1").endswith(
        "- T-1 Write the start page\n" + locale_text("de", "prompt.moreTasks").format(count=1)
    )


def test_a_long_description_is_shortened_with_a_pointer_to_the_context(scene: Scene) -> None:
    words = " ".join(f"word{n:04d}" for n in range(400))
    assert len(words) > start_prompt.DESCRIPTION_SHOWN
    assert change(scene, "T-3", description=words).status_code == 200
    prompt = dashboard_prompt(scene, "en", "T-3")
    head, assignment = prompt.split("**Assignment \u2013 T-3: Choose the colors**\n\n")
    assert head == general_part("en", "T-3", scene.worker.handle) + "\n\n"
    shown, pointer = assignment.rsplit("\n", 1)
    assert pointer == "\u2026 (shortened; read the whole text with `projects_context`)"
    # Cut at a space within the limit, so no word is cut in half.
    assert words.startswith(shown + " ")
    assert len(shown) <= start_prompt.DESCRIPTION_SHOWN
    assert len(shown) > start_prompt.DESCRIPTION_SHOWN - 20
    german = dashboard_prompt(scene, "de", "T-3")
    assert german.endswith("\n" + locale_text("de", "prompt.shortened"))
    # Up to the limit the text stays whole.
    exact = "x" * start_prompt.DESCRIPTION_SHOWN
    assert change(scene, "T-3", description=exact).status_code == 200
    assert dashboard_prompt(scene, "en", "T-3").endswith("\n\n" + exact)
    # A long text without a space or a line break is cut at the limit.
    assert change(scene, "T-3", description="y" * 3000).status_code == 200
    long_line = dashboard_prompt(scene, "en", "T-3")
    assert "y" * start_prompt.DESCRIPTION_SHOWN + "\n\u2026 (shortened" in long_line
    assert "y" * (start_prompt.DESCRIPTION_SHOWN + 1) not in long_line


# --- Notes for the worker -------------------------------------------------------------------------


def test_people_and_the_main_session_keep_the_notes(scene: Scene) -> None:
    assert change(scene, "M-1", workerNotes="Run the browser tests too.").status_code == 200
    mission = scene.owner.get(f"/api/projects/missions/{item_id(scene, 'M-1')}").json()
    assert mission["workerNotes"] == "Run the browser tests too."
    # An editor may change them, a viewer may not.
    editor = scene.workspace.editor.patch(
        f"/api/projects/tasks/{item_id(scene, 'T-3')}", {"workerNotes": "Ask before you merge."}
    )
    assert (editor.status_code, editor.json()["workerNotes"]) == (200, "Ask before you merge.")
    viewer = scene.workspace.viewer.patch(
        f"/api/projects/tasks/{item_id(scene, 'T-3')}", {"workerNotes": "Anything"}
    )
    assert viewer.status_code == 403
    # The main session, through projects_update_mission and projects_update_task.
    let_plan(scene)
    changed = planned(
        scene.manager,
        "projects_update_mission",
        {"mission": "M-1", "worker_notes": "Branch feat/launch."},
    )
    assert (changed["worker_notes"], changed["changed"]) == ("Branch feat/launch.", True)
    task = planned(scene.manager, "projects_update_task", {"task": "T-3", "worker_notes": ""})
    assert (task["worker_notes"], task["changed"]) == ("", True)
    assert dashboard_prompt(scene, "en", "M-1").endswith(
        "**Notes for the worker**\nBranch feat/launch."
    )
    assert "Notes for the worker" not in dashboard_prompt(scene, "en", "T-3")
    # Too long a text is refused.
    too_long = change(scene, "T-3", workerNotes="n" * 4001)
    assert (too_long.status_code, too_long.json()["detail"]["code"]) == (422, "text_too_long")


def test_notes_hold_no_token_and_no_key(scene: Scene) -> None:
    _, token = start(scene.worker, "T-3")
    for secret in (token, KEY, ACCESS_TOKEN):
        refused = change(scene, "T-3", workerNotes=f"Use {secret} to sign in.")
        assert (refused.status_code, refused.json()["detail"]["code"]) == (422, "text_holds_secret")
    assert change(scene, "T-3", workerNotes="Sign in with mp_ and your key.").status_code == 200
    # Names in code that start like a key are no keys.
    for name in (
        "mp_render_board_preview_png",
        "mpa_" + "refresh_the_access_of_every_connection_now",
    ):
        harmless = change(scene, "T-3", workerNotes=f"Rename {name} in draw.")
        assert harmless.status_code == 200, harmless.text
    # A key with a few characters cut off is still refused.
    refused = change(scene, "T-3", workerNotes=f"Use {KEY[:44]} here.")
    assert refused.status_code == 422, refused.text
    assert change(scene, "T-3", workerNotes="Sign in with mp_ and your key.").status_code == 200
    let_plan(scene)
    before = plan_state(scene)
    by_token = scene.manager.call(
        "projects_update_task", {"task": "T-3", "worker_notes": f"Token {token}"}
    )
    assert by_token.text == KEEP_OUT_OF_TEXT.format(name="worker_notes")
    by_key = scene.manager.call("projects_update_mission", {"mission": "M-1", "worker_notes": KEY})
    assert by_key.text == NOTES_REFUSED
    assert plan_state(scene) == before
    task = scene.owner.get(f"/api/projects/tasks/{item_id(scene, 'T-3')}").json()
    assert task["workerNotes"] == "Sign in with mp_ and your key."
    for text in (by_token.text, by_key.text, str(task)):
        assert token not in text
        assert KEY not in text


def test_a_prompt_that_would_hold_a_key_is_refused_and_releases_nothing(scene: Scene) -> None:
    # A description people wrote holds a key: the prompt is refused, here and to the main session.
    assert change(scene, "T-2", description=f"The key is {ACCESS_TOKEN}.").status_code == 200
    refused = prompt_of(scene, "T-2")
    assert (refused.status_code, refused.json()["detail"]["code"]) == (422, "prompt_holds_secret")
    let_plan(scene)
    before = plan_state(scene)
    given = scene.manager.call("projects_start_prompt", {"context": "T-2"})
    assert given.text == PROMPT_REFUSED.format(ref="T-2")
    assert ACCESS_TOKEN not in given.text
    assert plan_state(scene) == before
    # Without it, the prompt comes and the task is released.
    assert change(scene, "T-2", description="The key is in the vault.").status_code == 200
    assert prompt_of(scene, "T-2").status_code == 200
    assert planned(scene.manager, "projects_start_prompt", {"context": "T-2"})["created"] is True


def test_every_member_reads_the_prompt_and_reading_releases_nothing(scene: Scene) -> None:
    released = len(scene.overview()["releases"])
    for person in (scene.workspace.viewer, scene.workspace.editor, scene.owner):
        response = person.get(
            f"/api/projects/tasks/{item_id(scene, 'T-2')}/start-prompt?language=de"
        )
        assert response.status_code == 200, response.text
        assert response.json()["prompt"].startswith(general_part("de", "T-2", scene.worker.handle))
    assert len(scene.overview()["releases"]) == released
    outsider = scene.workspace.outsider.get(
        f"/api/projects/missions/{item_id(scene, 'M-1')}/start-prompt"
    )
    assert outsider.status_code == 404
    wrong = prompt_of(scene, "T-2", language="fr")
    assert wrong.status_code == 422
