"""Tests for prepared actions and the propose/execute tools.

Hermetic: no network. The executor and the /api/actions/execute endpoint use an
injected ``httpx.MockTransport``; proposing must make NO HTTP call at all.

Action kinds map to the factories' real task API:
  approve_plan   → POST /api/tasks/{id}/approve-plan
  approve_review → POST /api/tasks/{id}/worktree/create-pr  then  …/merge
  reject_review  → POST /api/tasks/{id}/apply-correction  {fix_request_md, triage, confirm}
  recover        → POST /api/tasks/{id}/recover
  delete_task    → DELETE /api/tasks/{id}
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
from cfactory.actions import (
    ActionStep,
    PreparedAction,
    _nothing_to_act_on,
    execute_action,
    is_safe_endpoint,
    propose_approve_plan,
    propose_approve_review,
    propose_delete_task,
    propose_recover,
    propose_reject_review,
)
from cfactory.app import action_transport_dep, audit_dep, create_app, store_dep
from cfactory.audit import AuditStore
from cfactory.config import Settings
from cfactory.models import CompletionEvent, Service
from fastapi.testclient import TestClient
from pydantic import ValidationError


def _seed(store, *, service: Service, correlation_key: str, task_id: str,
          status: str = "human_review", phase: str | None = None) -> None:
    store.upsert_from_event(
        CompletionEvent(
            correlation_key=correlation_key,
            service=service,
            task_id=task_id,
            status=status,
            phase=phase,
            updated_at=datetime.now(UTC),
        )
    )


class _RecordingTransport(httpx.MockTransport):
    """A MockTransport that records every request it handles."""

    def __init__(self, response: httpx.Response | None = None):
        self.requests: list[httpx.Request] = []
        resp = response or httpx.Response(200, json={"ok": True})

        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return resp

        super().__init__(handler)


# --------------------------------------------------------------------------
# propose_* tools build the right PreparedAction
# --------------------------------------------------------------------------

def test_propose_approve_plan(store):
    _seed(store, service=Service.PFACTORY, correlation_key="42", task_id="sess-1", status="planned")
    action = propose_approve_plan(store, "42")
    assert action is not None
    assert action.kind == "approve_plan"
    assert action.target_service == "pfactory"
    assert action.endpoint == "/api/tasks/sess-1/approve-plan"
    assert action.payload == {"approver": "cockpit"}


def test_propose_approve_review_creates_pr_then_merges(store):
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7")
    action = propose_approve_review(store, "42")
    assert action is not None
    assert action.kind == "approve_review"
    assert action.target_service == "aifactory"
    assert action.method == "POST"
    assert action.endpoint == "/api/tasks/ai-7/worktree/create-pr"
    assert len(action.follow_ups) == 1
    assert action.follow_ups[0].endpoint == "/api/tasks/ai-7/worktree/merge"


def test_propose_reject_review_carries_reason(store):
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7")
    action = propose_reject_review(store, "42", note="missing tests")
    assert action is not None
    assert action.kind == "reject_review"
    assert action.endpoint == "/api/tasks/ai-7/apply-correction"
    assert action.payload["reason"] == "missing tests"
    assert action.payload["source"] == "cockpit"
    assert "missing tests" in action.payload["fix_request_md"]
    assert action.payload["triage"]["failing_tests"][0]["reason"] == "missing tests"


def test_propose_reject_review_defaults_reason(store):
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7")
    action = propose_reject_review(store, "42", note="   ")
    assert action.payload["reason"] == "Rejected from the cockpit."


@pytest.mark.parametrize("reason", ["needs_input", "approval_rejected"])
@pytest.mark.parametrize("kind", ["approve_review", "reject_review"])
def test_paused_review_cannot_be_proposed(client, store, reason, kind):
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7")
    wi = store.get("42")
    wi.aifactory.extra["reviewReason"] = reason
    store.upsert_snapshot("42", Service.AIFACTORY, wi.aifactory)
    resp = client.post("/api/actions/propose", json={"kind": kind, "correlation_key": "42"})
    assert resp.status_code == 409
    assert "answer in AIFactory" in resp.json()["detail"]


@pytest.mark.parametrize("reason", ["needs_input", "approval_rejected"])
@pytest.mark.parametrize(
    "endpoint",
    [
        "/api/tasks/ai-7/worktree/create-pr",
        "/api/tasks/ai-7/apply-correction",
    ],
)
def test_execute_rechecks_live_pause_before_write(store, tmp_path, reason, endpoint):
    paths = []

    def handler(request):
        paths.append((request.method, request.url.path))
        return httpx.Response(200, json={"id": "ai-7", "reviewReason": reason})

    app = create_app()
    app.dependency_overrides[store_dep] = lambda: store
    app.dependency_overrides[action_transport_dep] = lambda: httpx.MockTransport(handler)
    app.dependency_overrides[audit_dep] = lambda: AuditStore(f"sqlite:///{tmp_path / 'audit.db'}")
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7")
    resp = TestClient(app).post(
        "/api/actions/execute",
        json={
            "kind": "approve_review" if endpoint.endswith("create-pr") else "reject_review",
            "correlation_key": "42",
            "target_service": "aifactory",
            "method": "POST",
            "endpoint": endpoint,
            "payload": {},
            "rationale": "prepared earlier",
        },
    )
    assert resp.json()["status_code"] == 409
    assert resp.json()["ok"] is False
    assert paths == [("GET", "/api/tasks/ai-7")]


def test_execute_guards_apply_correction_even_with_other_action_kind(store, tmp_path):
    paths = []

    def handler(request):
        paths.append((request.method, request.url.path))
        return httpx.Response(200, json={"id": "ai-7", "reviewReason": "needs_input"})

    app = create_app()
    app.dependency_overrides[store_dep] = lambda: store
    app.dependency_overrides[action_transport_dep] = lambda: httpx.MockTransport(handler)
    app.dependency_overrides[audit_dep] = lambda: AuditStore(f"sqlite:///{tmp_path / 'audit.db'}")
    resp = TestClient(app).post(
        "/api/actions/execute",
        json={
            "kind": "recover",
            "correlation_key": "42",
            "target_service": "aifactory",
            "method": "POST",
            "endpoint": "/api/tasks/ai-7/apply-correction",
            "payload": {},
            "rationale": "prepared earlier",
        },
    )
    assert resp.json()["status_code"] == 409
    assert paths == [("GET", "/api/tasks/ai-7")]


def _execute_against(store, tmp_path, task_body, endpoint, *, kind="recover", follow_ups=(), target="aifactory"):
    """Run one prepared action; return the envelope and what reached AIFactory."""
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        return httpx.Response(200, json=task_body if request.method == "GET" else {})

    app = create_app()
    app.dependency_overrides[store_dep] = lambda: store
    app.dependency_overrides[action_transport_dep] = lambda: httpx.MockTransport(handler)
    app.dependency_overrides[audit_dep] = lambda: AuditStore(f"sqlite:///{tmp_path / 'audit.db'}")
    resp = TestClient(app).post(
        "/api/actions/execute",
        json={
            "kind": kind,
            "correlation_key": "42",
            "target_service": target,
            "method": "POST",
            "endpoint": endpoint,
            "payload": {},
            "rationale": "prepared earlier",
            "follow_ups": [{"method": "POST", "endpoint": e} for e in follow_ups],
        },
    )
    return resp.json(), calls


@pytest.mark.parametrize("kind", ["recover", "delete_task", "approve_plan"])
@pytest.mark.parametrize("as_follow_up", [False, True])
@pytest.mark.parametrize(
    "endpoint",
    [
        "/api/tasks/ai-7/worktree/create-pr",
        "/api/tasks/ai-7/worktree/merge",
        "/api/tasks/ai-7/apply-correction",
        "/api/tasks/ai-7/worktree%2Fmerge/",
    ],
)
def test_pause_check_follows_destination_not_kind(store, tmp_path, kind, as_follow_up, endpoint):
    first = "/api/tasks/ai-7/recover" if as_follow_up else endpoint
    body, calls = _execute_against(
        store,
        tmp_path,
        {"id": "ai-7", "reviewReason": "needs_input"},
        first,
        kind=kind,
        follow_ups=[endpoint] if as_follow_up else [],
    )
    assert body["status_code"] == 409
    assert calls == [("GET", "/api/tasks/ai-7")]


@pytest.mark.parametrize(
    "endpoint",
    ["/api/worktree/merge", "/api/tasks/a/b/worktree/merge", "/other/tasks/ai-7/apply-correction"],
)
def test_unrecognised_approval_path_is_refused(store, tmp_path, endpoint):
    body, calls = _execute_against(store, tmp_path, {}, endpoint)
    assert body["status_code"] == 409
    assert calls == []


@pytest.mark.parametrize(
    "task_body",
    [
        {},
        {"success": False, "error": "nope"},
        {"id": "ai-7"},
        {"reviewReason": None},
        {"id": "other", "reviewReason": None},
        {"id": "ai-7", "reviewReason": False},
        {"id": "ai-7", "reviewReason": ["needs_input"]},
    ],
)
def test_pause_check_fails_closed_on_an_unproven_task_body(store, tmp_path, task_body):
    body, calls = _execute_against(store, tmp_path, task_body, "/api/tasks/ai-7/worktree/merge")
    assert body["status_code"] == 503
    assert calls == [("GET", "/api/tasks/ai-7")]


def test_doubly_encoded_destination_is_refused(store, tmp_path):
    body, calls = _execute_against(store, tmp_path, {}, "/api/tasks/ai-7/worktree%252Fmerge")
    assert body["status_code"] == 409
    assert calls == []


def test_refused_delete_keeps_the_card(store, tmp_path):
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7")
    body, _calls = _execute_against(
        store,
        tmp_path,
        {"id": "ai-7", "reviewReason": "needs_input"},
        "/api/tasks/ai-7/worktree/merge",
        kind="delete_task",
    )
    assert body["status_code"] == 409
    assert store.get("42") is not None


def test_unpaused_task_is_written_after_the_check(store, tmp_path):
    body, calls = _execute_against(
        store,
        tmp_path,
        {"id": "ai-7", "reviewReason": None},
        "/api/tasks/ai-7/worktree/create-pr",
        kind="approve_review",
        follow_ups=["/api/tasks/ai-7/worktree/merge"],
    )
    assert body["ok"] is True
    assert [method for method, _ in calls] == ["GET", "POST", "GET", "POST"]


@pytest.mark.parametrize(
    ("second", "status"),
    [
        (httpx.Response(200, json={"id": "ai-7", "reviewReason": "needs_input"}), 409),
        (httpx.Response(500), 503),
    ],
)
def test_pause_is_rechecked_before_each_approval_write(store, tmp_path, second, status):
    reads = [httpx.Response(200, json={"id": "ai-7", "reviewReason": None}), second]
    calls = []

    def handler(request):
        calls.append(request.method)
        return reads.pop(0) if request.method == "GET" else httpx.Response(200, json={})

    app = create_app()
    app.dependency_overrides[store_dep] = lambda: store
    app.dependency_overrides[action_transport_dep] = lambda: httpx.MockTransport(handler)
    app.dependency_overrides[audit_dep] = lambda: AuditStore(f"sqlite:///{tmp_path / 'audit.db'}")
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7")
    body = (
        TestClient(app)
        .post(
            "/api/actions/execute",
            json={
                "kind": "delete_task",
                "correlation_key": "42",
                "target_service": "aifactory",
                "method": "POST",
                "endpoint": "/api/tasks/ai-7/worktree/create-pr",
                "rationale": "prepared earlier",
                "follow_ups": [{"method": "POST", "endpoint": "/api/tasks/ai-7/worktree/merge"}],
            },
        )
        .json()
    )
    assert calls == ["GET", "POST", "GET"]
    assert (body["ok"], body["status_code"]) == (False, status)
    assert [s["endpoint"] for s in body["steps"]] == ["/api/tasks/ai-7/worktree/create-pr"]
    assert "Already done: POST /api/tasks/ai-7/worktree/create-pr" in body["error"]
    assert store.get("42") is not None


@pytest.mark.parametrize("target", ["tfactory", "pfactory"])
def test_target_sharing_the_aifactory_url_is_checked(store, tmp_path, monkeypatch, target):
    shared = Settings(**{f"{target}_api_url": "HTTP://LOCALHOST:3101/"})
    monkeypatch.setattr("cfactory.routes_actions.get_settings", lambda: shared)
    body, calls = _execute_against(
        store,
        tmp_path,
        {"id": "ai-7", "reviewReason": "needs_input"},
        "/api/tasks/ai-7/worktree/merge",
        target=target,
    )
    assert body["status_code"] == 409
    assert calls == [("GET", "/api/tasks/ai-7")]


def test_target_with_its_own_url_is_not_checked(store, tmp_path):
    _body, calls = _execute_against(
        store, tmp_path, {}, "/api/tasks/ai-7/worktree/merge", target="tfactory"
    )
    assert calls == [("POST", "/api/tasks/ai-7/worktree/merge")]


@pytest.mark.parametrize("write", ["create-pr", "merge"])
def test_plan_review_blocks_pr_and_merge(store, tmp_path, write):
    body, calls = _execute_against(
        store,
        tmp_path,
        {"id": "ai-7", "reviewReason": "plan_review"},
        f"/api/tasks/ai-7/worktree/{write}",
    )
    assert body["status_code"] == 409
    assert "plan" in body["error"]
    assert calls == [("GET", "/api/tasks/ai-7")]


@pytest.mark.parametrize("endpoint", ["approve-plan", "apply-correction"])
def test_plan_review_leaves_other_writes_alone(store, tmp_path, endpoint):
    body, calls = _execute_against(
        store,
        tmp_path,
        {"id": "ai-7", "reviewReason": "plan_review"},
        f"/api/tasks/ai-7/{endpoint}",
    )
    assert body["ok"] is True
    assert calls[-1] == ("POST", f"/api/tasks/ai-7/{endpoint}")


def test_propose_recover(store):
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7", status="in_progress")
    action = propose_recover(store, "42")
    assert action is not None
    assert action.endpoint == "/api/tasks/ai-7/recover"


def test_propose_delete_task_uses_delete_verb(store):
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7")
    action = propose_delete_task(store, "42")
    assert action is not None
    assert action.method == "DELETE"
    assert action.endpoint == "/api/tasks/ai-7"


def test_propose_delete_task_works_on_failed_terminal_task(store):
    # Regression: a FAILED task has only terminal stages, so _review_target
    # returned None and Remove was a no-op ("no actionable task for this item").
    # delete_task must still resolve the failed stage's task_id.
    _seed(
        store,
        service=Service.TFACTORY,
        correlation_key="bench-go-hello-1",
        task_id="bench-go-hello-1",
        status="planner_failed",
        phase="planner_initial_exception",
    )
    action = propose_delete_task(store, "bench-go-hello-1")
    assert action is not None
    assert action.method == "DELETE"
    assert action.target_service == "tfactory"
    assert action.endpoint == "/api/tasks/bench-go-hello-1"


# --------------------------------------------------------------------------
# PFactory plan-stage routing (#bug: plan sessions use /api/plan/sessions/{id}/*,
# not the AIFactory-style /api/tasks/{id} surface — and have no delete)
# --------------------------------------------------------------------------

def _seed_plan(store, key="013-probe2"):
    _seed(store, service=Service.PFACTORY, correlation_key=key, task_id=key,
          status="human_review", phase="plan")


def test_propose_approve_review_plan_uses_session_approve(store):
    _seed_plan(store)
    action = propose_approve_review(store, "013-probe2")
    assert action.target_service == "pfactory"
    assert action.method == "POST"
    assert action.endpoint == "/api/plan/sessions/013-probe2/approve"
    assert action.payload["approver"] == "cockpit"
    assert action.follow_ups == []  # no PR/merge for a plan


def test_propose_reject_review_plan_uses_session_reject(store):
    _seed_plan(store)
    action = propose_reject_review(store, "013-probe2", note="needs scope cut")
    assert action.endpoint == "/api/plan/sessions/013-probe2/reject"
    assert action.payload == {"approver": "cockpit", "feedback": "needs scope cut"}


def test_propose_recover_plan_uses_session_process(store):
    _seed_plan(store)
    action = propose_recover(store, "013-probe2")
    assert action.endpoint == "/api/plan/sessions/013-probe2/process"


def test_propose_delete_task_unsupported_for_plan(store):
    _seed_plan(store)
    # PFactory has no session delete — "remove" must not be proposable for a plan.
    assert propose_delete_task(store, "013-probe2") is None


def test_review_target_prefers_furthest_nonterminal_stage(store):
    # pfactory done (terminal) + aifactory in review → target aifactory.
    _seed(store, service=Service.PFACTORY, correlation_key="42", task_id="p1", status="done")
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7", status="human_review")
    action = propose_approve_review(store, "42")
    assert action.target_service == "aifactory"


@pytest.mark.parametrize(
    "proposer",
    [propose_approve_review, propose_reject_review, propose_recover, propose_delete_task],
)
def test_propose_returns_none_for_missing_workitem(store, proposer):
    assert proposer(store, "does-not-exist") is None


# --------------------------------------------------------------------------
# /api/actions/propose endpoint
# --------------------------------------------------------------------------

def test_propose_endpoint_returns_action(client, store):
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7")
    resp = client.post(
        "/api/actions/propose", json={"kind": "approve_review", "correlation_key": "42"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["kind"] == "approve_review"
    assert body["endpoint"] == "/api/tasks/ai-7/worktree/create-pr"


def test_propose_endpoint_passes_note(client, store):
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7")
    resp = client.post(
        "/api/actions/propose",
        json={"kind": "reject_review", "correlation_key": "42", "note": "no"},
    )
    assert resp.status_code == 200
    assert resp.json()["payload"]["reason"] == "no"


def test_propose_endpoint_404_for_missing_workitem(client):
    resp = client.post(
        "/api/actions/propose", json={"kind": "approve_review", "correlation_key": "nope"}
    )
    assert resp.status_code == 404


def test_propose_endpoint_409_when_no_stage_in_flight(client, store):
    # #467: the item exists, but its only stage is done. That is not "no work
    # item" (404); it is "nothing to act on", with the stage state as the reason.
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7", status="done")
    resp = client.post(
        "/api/actions/propose", json={"kind": "approve_review", "correlation_key": "42"}
    )
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert "aifactory is 'done'" in detail
    assert "no work item" not in detail


def test_propose_endpoint_409_for_delete_on_plan_only_item(client, store):
    _seed_plan(store)
    resp = client.post(
        "/api/actions/propose", json={"kind": "delete_task", "correlation_key": "013-probe2"}
    )
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert "plan sessions cannot be removed" in detail
    assert "use reject" in detail


@pytest.mark.parametrize("kind", ["approve_review", "reject_review", "recover"])
def test_nothing_to_act_on_names_terminal_stages(store, kind):
    _seed(store, service=Service.PFACTORY, correlation_key="42", task_id="p1", status="done")
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7", status="failed")
    msg = _nothing_to_act_on(kind, store.get("42"))
    assert msg.startswith(f"nothing to {kind} for '42'")
    assert "pfactory is 'done'" in msg
    assert "aifactory is 'failed'" in msg
    assert "no stage is in flight" in msg


def test_nothing_to_act_on_approve_plan_without_plan_task(store):
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7")
    msg = _nothing_to_act_on("approve_plan", store.get("42"))
    assert msg == "nothing to approve_plan for '42': no pfactory plan task"


def test_nothing_to_act_on_delete_plan_session(store):
    _seed_plan(store)
    msg = _nothing_to_act_on("delete_task", store.get("013-probe2"))
    assert msg == (
        "nothing to delete_task for '013-probe2': "
        "pfactory plan sessions cannot be removed; use reject"
    )


def test_propose_endpoint_400_for_unknown_kind(client, store):
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7")
    resp = client.post(
        "/api/actions/propose", json={"kind": "launch_missiles", "correlation_key": "42"}
    )
    assert resp.status_code == 400


def test_propose_makes_no_http_call(store):
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7")
    recorder = _RecordingTransport()
    app = create_app()
    app.dependency_overrides[store_dep] = lambda: store
    app.dependency_overrides[action_transport_dep] = lambda: recorder
    api = TestClient(app)

    resp = api.post(
        "/api/actions/propose", json={"kind": "approve_review", "correlation_key": "42"}
    )
    assert resp.status_code == 200
    assert recorder.requests == []  # no service was contacted


# --------------------------------------------------------------------------
# execute_action / /api/actions/execute
# --------------------------------------------------------------------------

def test_execute_action_hits_correct_url_and_method():
    recorder = _RecordingTransport(httpx.Response(201, json={"approved": True}))
    action = PreparedAction(
        kind="approve_plan", correlation_key="42", target_service="pfactory",
        method="POST", endpoint="/api/tasks/sess-1/approve-plan",
        payload={"approver": "cockpit"}, rationale="why",
    )
    result = execute_action(action, transport=recorder)
    assert result["status_code"] == 201
    assert result["ok"] is True
    assert result["body"] == {"approved": True}
    assert len(recorder.requests) == 1
    assert str(recorder.requests[0].url) == "http://localhost:3105/api/tasks/sess-1/approve-plan"


def test_execute_action_sends_bearer_token():
    recorder = _RecordingTransport()
    action = PreparedAction(
        kind="recover", correlation_key="42", target_service="aifactory",
        method="POST", endpoint="/api/tasks/ai-7/recover", payload={}, rationale="why",
    )
    execute_action(action, settings=Settings(upstream_token="sekret"), transport=recorder)
    assert recorder.requests[0].headers.get("authorization") == "Bearer sekret"


def test_execute_action_runs_follow_ups_in_order():
    recorder = _RecordingTransport()
    action = PreparedAction(
        kind="approve_review", correlation_key="42", target_service="aifactory",
        method="POST", endpoint="/api/tasks/ai-7/worktree/create-pr", payload={},
        follow_ups=[{"method": "POST", "endpoint": "/api/tasks/ai-7/worktree/merge", "payload": {}}],
        rationale="approve",
    )
    result = execute_action(action, transport=recorder)
    assert result["ok"] is True
    assert len(recorder.requests) == 2
    assert recorder.requests[0].url.path.endswith("/worktree/create-pr")
    assert recorder.requests[1].url.path.endswith("/worktree/merge")
    assert len(result["steps"]) == 2


@pytest.mark.parametrize("endpoint", [
    "/api/investigations", "/API/Investigations/x", "/api/investigationsX",
    "/api/tasks/../investigations", "/api//investigations",
    "%2Fapi%2Finvestigations", "%252Fapi%252Finvestigations",
    "/api/investigations%2F1",
    "/api/investigations?x=1", "/api/investigations%3Fx=1",
    "/api/investigations#x",
    "api/investigations",
    "./api/investigations/x",
    "/api/mcp-stdio/investigations", "/API/MCP-STDIO/Investigations/x",
    "%2Fapi%2Fmcp-stdio%2Finvestigations",
])
@pytest.mark.parametrize("follow_up", [False, True])
def test_execute_action_refuses_investigation_paths_before_any_call(endpoint, follow_up):
    recorder = _RecordingTransport()
    action = PreparedAction.model_construct(
        kind="recover", correlation_key="42", target_service="aifactory",
        method="POST", endpoint="/api/tasks/ai-7/recover" if follow_up else endpoint,
        payload={}, follow_ups=[ActionStep.model_construct(
            method="POST", endpoint=endpoint, payload={}
        )] if follow_up else [], rationale="why",
    )
    result = execute_action(action, transport=recorder)
    assert result["ok"] is False
    assert result["status_code"] == 403
    assert result["reason"] == "investigations_via_executor"
    assert result["refused_endpoint"] == endpoint
    assert result["steps"] == []
    assert recorder.requests == []


def test_execute_action_stops_chain_on_first_failure():
    # create-pr fails → merge must NOT run.
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    action = PreparedAction(
        kind="approve_review", correlation_key="42", target_service="aifactory",
        method="POST", endpoint="/api/tasks/ai-7/worktree/create-pr", payload={},
        follow_ups=[{"method": "POST", "endpoint": "/api/tasks/ai-7/worktree/merge"}],
        rationale="approve",
    )
    recorder = _RecordingTransport()
    recorder._handler = handler  # type: ignore[attr-defined]
    result = execute_action(action, transport=httpx.MockTransport(handler))
    assert result["ok"] is False
    assert len(result["steps"]) == 1  # merge never attempted


# --- Factory#460: a 200 that means "failed" -------------------------------
#
# AIFactory answered a merge GitHub REFUSED with `200 {"success": false}`. Judged
# on `resp.is_success` alone the cockpit said "Done.", the audit trail recorded
# `ok=true`, and the stop-on-failure guard above could never fire. `ok` must mean
# the operation succeeded, not that the HTTP call was answered.

# The exact body the deployed AIFactory returns for a refused merge.
_REFUSED = {
    "success": False,
    "error": "could not merge pull request #462; GitHub refused it",
}


def test_execute_action_treats_success_false_body_as_failure():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_REFUSED)

    action = PreparedAction(
        kind="approve_review", correlation_key="42", target_service="aifactory",
        method="POST", endpoint="/api/tasks/ai-7/worktree/merge", payload={},
        rationale="approve",
    )
    result = execute_action(action, transport=httpx.MockTransport(handler))
    assert result["ok"] is False, "a refused merge must never audit as ok=true"
    assert result["status_code"] == 200  # the status really was 200
    assert result["error"] == _REFUSED["error"]  # and the reason is surfaced


def test_execute_action_stops_chain_on_a_200_wrapped_failure():
    # The sharper edge: create-pr fails in-body, so the merge follow-up must not
    # run. Nothing must be merged for a PR that never opened.
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, json=_REFUSED)

    action = PreparedAction(
        kind="approve_review", correlation_key="42", target_service="aifactory",
        method="POST", endpoint="/api/tasks/ai-7/worktree/create-pr", payload={},
        follow_ups=[{"method": "POST", "endpoint": "/api/tasks/ai-7/worktree/merge"}],
        rationale="approve",
    )
    result = execute_action(action, transport=httpx.MockTransport(handler))
    assert result["ok"] is False
    assert len(calls) == 1, f"merge ran after create-pr failed: {calls}"


def test_execute_action_still_succeeds_on_a_success_true_body():
    # The guard must not fire on the success envelope, nor on a body with no
    # `success` key at all (PFactory's session endpoints return plain objects).
    for body in ({"success": True, "data": {"merged": True}}, {"id": 7}, []):
        action = PreparedAction(
            kind="recover", correlation_key="42", target_service="aifactory",
            method="POST", endpoint="/api/tasks/ai-7/recover", payload={},
            rationale="why",
        )
        result = execute_action(
            action,
            transport=httpx.MockTransport(lambda r, b=body: httpx.Response(200, json=b)),
        )
        assert result["ok"] is True, f"false alarm on {body!r}"
        assert "error" not in result


def test_execute_action_reports_a_bare_success_false_body():
    # No `error`/`detail`/`message` key: still a failure, with a usable reason.
    action = PreparedAction(
        kind="recover", correlation_key="42", target_service="aifactory",
        method="POST", endpoint="/api/tasks/ai-7/recover", payload={}, rationale="why",
    )
    result = execute_action(
        action,
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"success": False})
        ),
    )
    assert result["ok"] is False
    assert result["error"]


def test_execute_action_swallows_transport_errors():
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    action = PreparedAction(
        kind="recover", correlation_key="42", target_service="aifactory",
        method="POST", endpoint="/api/tasks/ai-7/recover", payload={}, rationale="why",
    )
    result = execute_action(action, transport=httpx.MockTransport(boom))
    assert result["status_code"] == 0
    assert result["ok"] is False
    assert "error" in result


def test_execute_action_unknown_target_service():
    action = PreparedAction(
        kind="recover", correlation_key="42", target_service="bogus",
        method="POST", endpoint="/api/tasks/x/recover", payload={}, rationale="why",
    )
    result = execute_action(action)
    assert result["status_code"] == 0
    assert result["ok"] is False


def test_execute_endpoint_runs_confirmed_action(client_with_transport):
    api, recorder = client_with_transport
    body = {
        "kind": "delete_task", "correlation_key": "42", "target_service": "aifactory",
        "method": "DELETE", "endpoint": "/api/tasks/ai-7", "payload": {}, "rationale": "remove",
    }
    resp = api.post("/api/actions/execute", json=body)
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert len(recorder.requests) == 1
    assert recorder.requests[0].method == "DELETE"
    assert str(recorder.requests[0].url) == "http://localhost:3101/api/tasks/ai-7"


def test_execute_endpoint_audits_a_200_wrapped_refusal_as_not_ok(store, tmp_path):
    # Factory#460, the durable half: the reviewer being told "Done." is bad, the
    # audit trail AGREEING is what makes it unrecoverable. `ok` in the record
    # must mean the operation succeeded.
    recorder = _RecordingTransport(httpx.Response(200, json=_REFUSED))
    app = create_app()
    app.dependency_overrides[store_dep] = lambda: store
    app.dependency_overrides[action_transport_dep] = lambda: recorder
    audit = AuditStore(f"sqlite:///{tmp_path / 'a.db'}")
    app.dependency_overrides[audit_dep] = lambda: audit
    api = TestClient(app)
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7")

    resp = api.post(
        "/api/actions/execute",
        json={
            "kind": "approve_review", "correlation_key": "42",
            "target_service": "aifactory", "method": "POST",
            "endpoint": "/api/tasks/ai-7/worktree/merge", "payload": {},
            "rationale": "approve",
        },
    )
    assert resp.status_code == 200  # the cockpit's own call was answered
    assert resp.json()["ok"] is False  # ...but the merge was refused

    entries = audit.list()
    assert len(entries) == 1
    assert entries[0].ok is False, "the audit trail recorded a refused merge as ok"


def test_execute_delete_task_prunes_local_card(client_with_transport, store):
    # Remove must also clear CFactory's own board, not just the upstream task.
    api, _recorder = client_with_transport
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7")
    assert store.get("42") is not None
    body = {
        "kind": "delete_task", "correlation_key": "42", "target_service": "aifactory",
        "method": "DELETE", "endpoint": "/api/tasks/ai-7", "payload": {}, "rationale": "remove",
    }
    resp = api.post("/api/actions/execute", json=body)
    assert resp.status_code == 200
    assert resp.json()["work_item_removed"] is True
    assert store.get("42") is None  # card gone from the cockpit


def test_execute_refused_delete_task_preserves_work_item_and_audits(store, tmp_path):
    recorder = _RecordingTransport()
    audit = AuditStore(f"sqlite:///{tmp_path / 'audit.db'}")
    app = create_app()
    app.dependency_overrides[store_dep] = lambda: store
    app.dependency_overrides[action_transport_dep] = lambda: recorder
    app.dependency_overrides[audit_dep] = lambda: audit
    _seed(store, service=Service.AIFACTORY, correlation_key="42", task_id="ai-7")

    endpoint = "/api/tasks/../investigations/1"
    resp = TestClient(app).post("/api/actions/execute", json={
        "kind": "delete_task", "correlation_key": "42", "target_service": "aifactory",
        "method": "DELETE", "endpoint": "/api/tasks/ai-7", "payload": {},
        "follow_ups": [{"method": "POST", "endpoint": endpoint}], "rationale": "remove",
    })
    assert resp.status_code == 200
    assert resp.json()["status_code"] == 403
    assert resp.json()["reason"] == "investigations_via_executor"
    assert "work_item_removed" not in resp.json()
    assert store.get("42") is not None
    assert recorder.requests == []
    entries = audit.list()
    assert len(entries) == 1
    assert entries[0].kind == "investigation_executor_refused"
    assert entries[0].endpoint == endpoint
    assert entries[0].status_code == 403
    assert entries[0].ok is False


def test_execute_delete_task_prunes_card_even_when_upstream_fails(store, tmp_path):
    # Orphan case: a failed task whose upstream is already gone (404). The
    # upstream DELETE fails but the card MUST still leave the cockpit.
    recorder = _RecordingTransport(httpx.Response(404, json={"detail": "not found"}))
    app = create_app()
    app.dependency_overrides[store_dep] = lambda: store
    app.dependency_overrides[action_transport_dep] = lambda: recorder
    app.dependency_overrides[audit_dep] = lambda: AuditStore(f"sqlite:///{tmp_path / 'a.db'}")
    api = TestClient(app)
    _seed(
        store, service=Service.TFACTORY, correlation_key="bench-1",
        task_id="bench-1", status="planner_failed",
    )
    body = {
        "kind": "delete_task", "correlation_key": "bench-1", "target_service": "tfactory",
        "method": "DELETE", "endpoint": "/api/tasks/bench-1", "payload": {}, "rationale": "remove",
    }
    resp = api.post("/api/actions/execute", json=body)
    assert resp.status_code == 200
    # Upstream 404 = task ALREADY gone; combined with the local prune the Remove
    # goal is achieved, so the action reports SUCCESS — the cockpit no longer
    # shows a confusing "Failed (404)" for a task it actually removed.
    assert resp.json()["ok"] is True
    assert resp.json()["status_code"] == 200
    assert resp.json()["work_item_removed"] is True  # local card removed
    assert store.get("bench-1") is None


# --------------------------------------------------------------------------
# SSRF guard: endpoint must be a root-relative path; method allow-listed
# --------------------------------------------------------------------------

@pytest.mark.parametrize("bad", [
    "http://evil.example.com/steal",
    "https://169.254.169.254/latest/meta-data/",
    "//evil.example.com/x",
    "ftp://host/x",
    "not-a-path",
])
def test_is_safe_endpoint_rejects_absolute_and_protocol_relative(bad):
    assert is_safe_endpoint(bad) is False


@pytest.mark.parametrize("ok", ["/api/x", "/api/tasks/1/approve-plan", "/"])
def test_is_safe_endpoint_allows_root_relative(ok):
    assert is_safe_endpoint(ok) is True


def test_prepared_action_rejects_absolute_endpoint():
    with pytest.raises(ValidationError):
        PreparedAction(kind="recover", correlation_key="1", target_service="aifactory",
                       method="POST", endpoint="http://169.254.169.254/x", payload={}, rationale="x")


def test_prepared_action_rejects_bad_method():
    with pytest.raises(ValidationError):
        PreparedAction(kind="recover", correlation_key="1", target_service="aifactory",
                       method="CONNECT", endpoint="/api/x", payload={}, rationale="x")


def test_execute_endpoint_rejects_absolute_endpoint_and_makes_no_call(client_with_transport):
    api, recorder = client_with_transport
    body = {
        "kind": "recover", "correlation_key": "42", "target_service": "aifactory",
        "method": "GET", "endpoint": "http://169.254.169.254/latest/meta-data/",
        "payload": {}, "rationale": "x",
    }
    resp = api.post("/api/actions/execute", json=body)
    assert resp.status_code == 422
    assert recorder.requests == []  # no SSRF — nothing was contacted


def test_execute_action_guard_blocks_absolute_endpoint():
    recorder = _RecordingTransport()
    action = PreparedAction.model_construct(
        kind="recover", correlation_key="1", target_service="aifactory",
        method="GET", endpoint="http://169.254.169.254/x", payload={}, follow_ups=[], rationale="x",
    )
    result = execute_action(action, transport=recorder)
    assert result["ok"] is False
    assert recorder.requests == []


@pytest.fixture
def client_with_transport(store, tmp_path):
    recorder = _RecordingTransport()
    app = create_app()
    app.dependency_overrides[store_dep] = lambda: store
    app.dependency_overrides[action_transport_dep] = lambda: recorder
    audit = AuditStore(f"sqlite:///{tmp_path / 'audit.db'}")
    app.dependency_overrides[audit_dep] = lambda: audit
    return TestClient(app), recorder


@pytest.mark.parametrize("upstream", ["shared", None])  # None: the guard must test the selected token
@pytest.mark.parametrize(
    ("svc", "expected"), [("pfactory", "p"), ("aifactory", "a"), ("tfactory", "t")]
)
def test_execute_action_sends_the_targets_own_token(svc, expected, upstream):
    recorder = _RecordingTransport()
    action = PreparedAction(
        kind="recover", correlation_key="42", target_service=svc,
        method="POST", endpoint="/api/tasks/x/recover", payload={}, rationale="why",
    )
    settings = Settings(
        upstream_token=upstream, pfactory_token="p", aifactory_token="a", tfactory_token="t"
    )
    execute_action(action, settings=settings, transport=recorder)
    assert recorder.requests[0].headers.get("authorization") == f"Bearer {expected}"
