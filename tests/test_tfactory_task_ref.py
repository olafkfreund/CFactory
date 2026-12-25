"""#672: recover, remove and stop of a TFactory task name its project when known."""
# ruff: noqa: F811 — pytest fixtures imported from the card tests

import json

import httpx
import pytest
from cfactory import actions
from cfactory.adapters import hydrate
from cfactory.adapters.tfactory import TFactoryAdapter
from cfactory.store import WorkItemStore
from cfactory.upstream_ws import parse_upstream_message
from test_card_stage_actions import (  # noqa: F401 — fixtures
    TEST_DOOR,
    _coded,
    _entry,
    _restore_keystore,
    act,
    audit,
    cards,
    client,
    complete,
    items,
    stop,
    upstream,
)

ROW = {"spec_id": "FCT-1", "status": "planning"}
RECOVER = "/api/tasks/{}/recover"


@pytest.fixture
def store(tmp_path):
    return WorkItemStore(f"sqlite:///{tmp_path / 'w.db'}")


def poll(store, *rows):
    listing = httpx.MockTransport(lambda _request: httpx.Response(200, json=list(rows)))
    hydrate(store, TFactoryAdapter("http://tf", transport=listing).list_items())


def event(client, event_id, task_id="FCT-1", **fields):
    body = {
        "id": event_id,
        "correlation_key": "FCT-1",
        "service": "tfactory",
        "task_id": task_id,
        "status": "planning",
        **fields,
    }
    resp = client.post("/api/events", json=body)
    assert resp.status_code < 300, resp.text


def endpoint(store, kind="delete_task"):
    return actions.propose(store, kind, "FCT-1").endpoint


@pytest.mark.parametrize("kind,suffix", [("recover", "/recover"), ("delete_task", "")])
def test_polled_task_is_addressed_with_its_project(store, kind, suffix):
    poll(store, {**ROW, "project_id": "proj-a"})

    assert endpoint(store, kind) == f"/api/tasks/proj-a:FCT-1{suffix}"


@pytest.mark.parametrize("kind", ["approve_review", "reject_review"])
def test_approve_and_reject_keep_the_bare_id(store, kind):
    # With the project, TFactory's create-pr and merge would start writing (#672).
    poll(store, {**ROW, "project_id": "proj-a"})

    prepared = actions.propose(store, kind, "FCT-1")

    paths = [prepared.endpoint] + [step.endpoint for step in prepared.follow_ups]
    assert all("/api/tasks/FCT-1/" in path for path in paths)


def test_id_that_already_names_a_project_is_left_alone():
    assert actions.task_ref("proj-a:FCT-1", "proj-b") == "proj-a:FCT-1"


@pytest.mark.parametrize("name", ["project_id", "projectId"])
def test_live_message_keeps_its_project(name):
    message = {"payload": {"taskId": "FCT-1", "status": "planning", name: "proj-a"}}

    assert parse_upstream_message("tfactory", json.dumps(message)).project_id == "proj-a"


def test_no_project_known_keeps_the_bare_id(store):
    poll(store, ROW)

    assert endpoint(store) == "/api/tasks/FCT-1"


def test_same_spec_id_on_two_work_items_names_each_project(store):
    poll(
        store,
        {**ROW, "correlation_key": "org/a#1", "project_id": "proj-a"},
        {**ROW, "correlation_key": "org/b#1", "projectId": "proj-b"},
    )

    for key, project in (("org/a#1", "proj-a"), ("org/b#1", "proj-b")):
        prepared = actions.propose(store, "delete_task", key)
        assert prepared.endpoint == f"/api/tasks/{project}:FCT-1"


@pytest.mark.parametrize("other", [{"project_id": "proj-b"}, {}])
def test_two_projects_on_one_work_item_name_neither(store, other):
    poll(store, {**ROW, "project_id": "proj-a"})
    assert endpoint(store) == "/api/tasks/proj-a:FCT-1"

    poll(store, {**ROW, **other}, {**ROW, "project_id": "proj-a"})

    assert endpoint(store) == "/api/tasks/FCT-1"


def test_replacement_task_restarts_the_stall_clock(store):
    poll(store, {**ROW, "correlation_key": "FCT-1", "project_id": "proj-a"})
    before = store.get("FCT-1")

    replacement = {**ROW, "spec_id": "FCT-2", "correlation_key": "FCT-1"}
    poll(store, {**replacement, "project_id": "proj-b"})

    assert endpoint(store) == "/api/tasks/proj-b:FCT-2"
    assert store.get("FCT-1").updated_at > before.updated_at


@pytest.mark.parametrize("value", [7, "", ["proj-a"], {"id": "proj-a"}])
def test_project_that_is_not_a_string_is_ignored(client, items, value):
    event(client, "ev-1", project_id=value)  # accepted, not a 422
    assert endpoint(items) == "/api/tasks/FCT-1"

    poll(items, {**ROW, "project_id": value})
    assert endpoint(items) == "/api/tasks/FCT-1"


def test_stored_row_gains_the_project_without_restarting_the_stall_clock(client, items):
    event(client, "ev-1", verification={"level": "VAL-2"})
    before = items.get("FCT-1")

    poll(items, {**ROW, "project_id": "proj-a"})

    after = items.get("FCT-1")
    assert endpoint(items) == "/api/tasks/proj-a:FCT-1"
    assert after.tfactory.extra["verification"] == {"level": "VAL-2"}
    assert after.updated_at == before.updated_at


def test_event_project_is_used_and_kept_for_the_same_task_only(client, items):
    event(client, "ev-1", project_id="proj-a")
    assert endpoint(items) == "/api/tasks/proj-a:FCT-1"

    event(client, "ev-2", status="testing")
    assert endpoint(items) == "/api/tasks/proj-a:FCT-1"

    event(client, "ev-3", task_id="FCT-2")
    assert endpoint(items) == "/api/tasks/FCT-2"


@pytest.mark.parametrize(
    "named,ref",
    [
        ({"workspace_project_id": "proj-a"}, "proj-a:task-7"),
        ({"workspaceProjectId": "proj-a"}, "proj-a:task-7"),
        ({"workspace_project_id": 7}, "task-7"),
    ],
)
def test_stop_of_a_test_stage_names_the_project(client, cards, upstream, named, ref):
    upstream.overrides[TEST_DOOR] = (200, {"task_id": "task-7", "project_id": "aif-1", **named})
    key, _ = _coded(client, cards)
    complete(client, "aifactory", "ev-code")
    act(client, key, "test")

    stop(client, key, _entry(cards, key, "test"), "test")

    assert upstream.paths[-1] == f"/api/tasks/{ref}/stop"
