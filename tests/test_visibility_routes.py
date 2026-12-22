"""REST reads and actions under project grants (#636, the work-item half of #623)."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
from cfactory import visibility
from cfactory.adapters import AIFactoryAdapter, TFactoryAdapter
from cfactory.api_deps import adapters_dep, copilot_dep, progress_hub_dep
from cfactory.copilot import Copilot
from cfactory.models import CompletionEvent, Service
from cfactory.progress import LiveProgress, LiveProgressHub
from test_visibility import FACTORY_KEY, env, headers, make_env  # noqa: F401 — fixtures

_LIST_ROUTES = [
    "/api/workitems",
    "/api/search?q=1",
    "/api/needs-you/count",
    "/api/rollups",
    "/api/tokens",
    "/api/tokens/by_worker",
    "/api/anomalies",
    "/api/activity",
]
_KEY_ROUTES = [
    "/api/workitems/{key}",
    "/api/workitems/{key}/timeline",
    "/api/workitems/{key}/process",
    "/api/workitems/{key}/evidence/screenshots/a.png",
    "/api/tasks/{key}/worker-progress",
    "/api/tasks/{key}/cost-routing",
]


def _get(env, path, who):
    return env.client.get(path, headers=headers(who))


@pytest.mark.parametrize("path", _LIST_ROUTES)
def test_lists_hold_only_the_callers_projects(env, path):
    env.items()
    for key, repo in (("alpha-1", "acme/alpha"), ("beta-1", "acme/beta")):
        usage = {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2, "cost_usd": 0.1}
        stage = {"service": "tfactory", "task_id": f"tf-{key}"}
        env.event(key, repo, status="failed", usage=usage, id=f"usage-{key}", **stage)
        worker = {"worker_id": "w", "provider": "claude", "model": "m", "total_tokens": 2}
        env.event(key, repo, status="running", phase="worker", worker=worker, **stage)
    everything = _get(env, path, "owner").text
    for who in ("alice", "vera"):
        response = _get(env, path, who)
        assert response.status_code == 200
        assert "beta-1" not in response.text and "loose-1" not in response.text
    if "count" not in path and "rollups" not in path:  # those two are bare numbers
        assert "alpha-1" in everything


def test_counts_follow_the_filter(env):
    env.items()
    for who, total in (("alice", 1), ("owner", 3)):
        assert _get(env, "/api/needs-you/count", who).json()["count"] == total
        assert _get(env, "/api/workitems", who).json()["count"] == total
        rollups = _get(env, "/api/rollups", who).json()
        assert rollups["total_work_items"] == rollups["total_events"] == total
        assert rollups["by_stage"] == {"plan": 0, "code": total, "test": 0}


@pytest.mark.parametrize("path", _KEY_ROUTES)
def test_a_hidden_key_answers_like_an_unknown_one(env, path):
    env.items()
    hidden = _get(env, path.format(key="beta-1"), "alice")
    unknown = _get(env, path.format(key="nope-1"), "alice")
    assert hidden.status_code == unknown.status_code
    assert hidden.text == unknown.text.replace("nope-1", "beta-1")


def test_a_hidden_items_worker_series_and_evidence_stay_hidden(env):
    env.items()
    worker = {"worker_id": "w", "provider": "claude", "model": "m", "total_tokens": 2}
    env.event("beta-1", "acme/beta", status="running", phase="worker_progress", worker=worker)
    env.event("beta-1", "acme/beta", service="tfactory", task_id="tf-beta-1", status="completed")
    fetched: list[str] = []

    def media(request):
        fetched.append(request.url.path)
        return httpx.Response(200, content=b"png", headers={"content-type": "image/png"})

    env.app.dependency_overrides[adapters_dep] = lambda: [
        TFactoryAdapter("http://tf", transport=httpx.MockTransport(media))
    ]
    series = "/api/tasks/beta-1/worker-progress"
    evidence = "/api/workitems/beta-1/evidence/screenshots/a.png"
    for who in ("alice", "vera"):
        assert _get(env, series, who).json()["series"] == []
        assert _get(env, evidence, who).status_code == 404
    assert fetched == []
    assert _get(env, series, "owner").json()["series"]
    assert _get(env, evidence, "owner").content == b"png"
    assert len(fetched) == 1


def test_key_only_and_admin_callers_get_the_same_payload(env, monkeypatch):
    env.items()
    monkeypatch.setattr(visibility, "repo_table", lambda *_a: pytest.fail("repository read"))
    keyed = env.client.get("/api/audit", headers={"Authorization": f"Bearer {FACTORY_KEY}"})
    assert keyed.status_code == 200
    for path in ("/api/rollups", "/api/tokens", "/api/activity"):
        assert _get(env, path, "owner").json() == (
            env.client.get(path, headers={"Authorization": f"Bearer {FACTORY_KEY}"}).json()
        )


def test_without_a_binding_nothing_changes(make_env, monkeypatch):
    env = make_env(AIFACTORY_GRANTS=None)
    env.items()
    monkeypatch.setattr(visibility, "repo_table", lambda *_a: pytest.fail("repository read"))
    bare = env.client.get("/api/workitems", headers={"Authorization": headers()["Authorization"]})
    assert bare.status_code == 200 and bare.json()["count"] == 3


def test_grants_down_is_503_with_no_data(env):
    env.items()
    env.down.add("alice")
    for path in ("/api/workitems", "/api/activity", "/api/progress", "/api/audit"):
        response = _get(env, path, "alice")
        assert response.status_code == 503
        assert "alpha-1" not in response.text


def test_a_browser_key_needs_a_token(env):
    assert env.client.get("/api/workitems", headers=headers()).status_code == 401


def test_another_tenants_retained_row_is_hidden_with_multi_tenant_off(env):
    env.store.scoped("other").upsert_from_event(
        CompletionEvent(
            correlation_key="kept-1",
            service="aifactory",
            task_id="t",
            status="coding",
            repo="acme/alpha",
        )
    )
    assert _get(env, "/api/workitems", "alice").json()["count"] == 0
    assert _get(env, "/api/workitems/kept-1", "alice").status_code == 404


def test_progress_needs_the_recorded_writer_on_the_same_row(env):
    env.items()
    hub = LiveProgressHub()
    env.app.dependency_overrides[progress_hub_dep] = lambda: hub

    def record(key: str, writer: str | None, row: datetime | None) -> None:
        hub.update(
            LiveProgress(
                correlation_key=key,
                service=Service.AIFACTORY,
                updated_at=datetime.now(UTC),
                writer=writer,
                row=row,
            )
        )

    def shown(who: str) -> set[str]:
        return {p["correlation_key"] for p in _get(env, "/api/progress", who).json()["items"]}

    record("alpha-1", "aifactory:t-alpha-1", env.store.version("alpha-1")[0])
    record("beta-1", "aifactory:t-beta-1", env.store.version("beta-1")[0])
    record("gone-1", "aifactory:t", datetime.now(UTC))
    assert shown("alice") == {"alpha-1"}
    assert shown("owner") == {"alpha-1", "beta-1", "gone-1"}
    record("alpha-1", "aifactory:someone-else", env.store.version("alpha-1")[0])
    assert shown("alice") == set()
    record("alpha-1", "aifactory:t-alpha-1", datetime(2020, 1, 1))  # a replaced row
    assert shown("alice") == set()


def _agents(env, *tasks):
    def adapters():
        def respond(request):
            if request.url.path == "/api/capabilities":
                return httpx.Response(200, json={"rmux": True})
            return httpx.Response(200, json={"tasks": list(tasks)})

        return [AIFactoryAdapter("http://ai", transport=httpx.MockTransport(respond))]

    env.app.dependency_overrides[adapters_dep] = adapters


def test_live_agents_lists_only_recorded_tasks_of_visible_items(env):
    env.items()
    _agents(
        env,
        *(
            {"id": spec, "status": "coding", "correlation_key": key}
            for spec, key in (
                ("t-alpha-1", "alpha-1"),
                ("t-other", "alpha-1"),
                ("t-beta-1", "beta-1"),
                ("t-new", "nope-1"),
            )
        ),
    )
    listed = _get(env, "/api/live-agents", "alice").json()
    assert listed["count"] == 1
    assert [a["spec_id"] for a in listed["agents"]] == ["t-alpha-1"]
    assert _get(env, "/api/live-agents", "owner").json()["count"] == 4


def test_a_task_now_reporting_another_repository_is_not_listed(env):
    env.items()
    task = {"id": "t-alpha-1", "status": "coding", "correlation_key": "alpha-1"}
    _agents(env, task | {"repo": "acme/beta"})
    assert _get(env, "/api/live-agents", "alice").json()["count"] == 0
    assert _get(env, "/api/live-agents", "owner").json()["count"] == 1
    _agents(env, task | {"repo": "acme/alpha"})
    listed = _get(env, "/api/live-agents", "alice").json()
    assert listed["count"] == 1 and "repo" not in listed["agents"][0]


def test_the_copilot_reads_the_callers_board(env):
    env.items()
    seen: list[str] = []
    copilot = Copilot(env.store, runner=lambda _q, context, _s: seen.append(context) or "ok")
    env.app.dependency_overrides[copilot_dep] = lambda: copilot
    for who, total in (("alice", 1), ("owner", 3)):
        answer = env.client.post("/api/copilot/ask", json={"question": "?"}, headers=headers(who))
        assert answer.json()["work_items_considered"] == total
    assert "beta-1" not in seen[0] and "beta-1" in seen[1]


def test_refresh_gives_a_restricted_caller_no_counts(env):
    env.app.dependency_overrides[adapters_dep] = lambda: [
        AIFactoryAdapter("http://ai", transport=env.transport)
    ]
    assert env.client.post("/api/refresh", headers=headers("alice")).json() == {"refreshed": {}}
    assert env.client.post("/api/refresh", headers=headers("owner")).json()["refreshed"]


def test_the_audit_trail_is_for_org_admins(env):
    for path in ("/api/audit", "/api/audit/chain"):
        assert _get(env, path, "alice").status_code == 403
        assert _get(env, path, "owner").status_code == 200


# ── actions ──────────────────────────────────────────────────────────────────


def _proposal(env, kind, key, who="owner"):
    body = {"kind": kind, "correlation_key": key}
    return env.client.post("/api/actions/propose", json=body, headers=headers(who))


def _execute(env, action, who):
    return env.client.post("/api/actions/execute", json=action, headers=headers(who))


def test_propose_hides_like_unknown(env):
    env.items()
    assert _proposal(env, "recover", "alpha-1", "alice").status_code == 200
    hidden = _proposal(env, "recover", "beta-1", "alice")
    unknown = _proposal(env, "recover", "nope-1", "alice")
    assert hidden.status_code == unknown.status_code == 404
    assert hidden.text == unknown.text.replace("nope-1", "beta-1")


@pytest.mark.parametrize(
    "kind", ["approve_review", "reject_review", "recover", "delete_task"]
)
def test_a_member_runs_what_is_proposed(env, kind):
    env.items()
    action = _proposal(env, kind, "alpha-1", "alice").json()
    response = _execute(env, action, "alice")
    assert response.status_code == 200 and response.json()["ok"], response.text
    assert env.upstream


@pytest.mark.parametrize(
    ("who", "key", "status"),
    [("vera", "alpha-1", 403), ("alice", "beta-1", 404), ("alice", "loose-1", 404)],
)
def test_execute_needs_member_on_the_items_project(env, who, key, status):
    env.items()
    action = _proposal(env, "recover", key).json()
    env.upstream.clear()
    assert _execute(env, action, who).status_code == status
    assert env.upstream == []


def test_an_admin_runs_an_action_on_an_item_with_no_project(env):
    env.items()
    action = _proposal(env, "recover", "loose-1").json()
    assert _execute(env, action, "owner").json()["ok"]


@pytest.mark.parametrize(
    "change",
    [
        {"endpoint": "/api/tasks/t-beta-1/recover"},
        {"payload": {"source": "elsewhere"}},
        {"target_service": "tfactory"},
        {"follow_ups": [{"method": "DELETE", "endpoint": "/api/tasks/t-beta-1"}]},
    ],
)
def test_a_visible_key_cannot_carry_another_request(env, change):
    env.items()
    action = _proposal(env, "recover", "alpha-1").json() | change
    assert _execute(env, action, "alice").status_code == 403
    assert env.upstream == []


@pytest.mark.parametrize("change", ["replaced", "completed"])
def test_a_row_changed_during_a_delete_survives(env, change):
    env.items()
    action = _proposal(env, "delete_task", "alpha-1", "alice").json()

    def meanwhile(request):
        if request.method != "DELETE":
            return
        if change == "replaced":
            env.store.delete("alpha-1")
            env.event("alpha-1", "acme/beta", task_id="new")
        else:
            env.event("alpha-1", "acme/alpha", status="done", id="finished")

    env.on_upstream = meanwhile
    assert _execute(env, action, "alice").json()["work_item_removed"] is False
    assert env.store.get("alpha-1") is not None


def test_a_row_replaced_before_the_proposal_is_409(env, monkeypatch):
    from cfactory import routes_actions  # noqa: PLC0415

    env.items()
    action = _proposal(env, "recover", "alpha-1", "alice").json()
    propose = routes_actions.propose

    def replaced(*args):
        env.store.delete("alpha-1")
        env.event("alpha-1", "acme/beta", task_id="t-alpha-1")
        return propose(*args)

    monkeypatch.setattr(routes_actions, "propose", replaced)
    env.upstream.clear()
    assert _execute(env, action, "alice").status_code == 409
    assert env.upstream == []
