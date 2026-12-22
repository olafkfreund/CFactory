"""Tests for the service adapters (#7-#9) using a mock HTTP transport."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from cfactory.adapters import (
    AIFactoryAdapter,
    AdapterError,
    PFactoryAdapter,
    TFactoryAdapter,
    hydrate,
)
from cfactory.models import Service


def _transport(payload, status=200):
    return httpx.MockTransport(lambda request: httpx.Response(status, json=payload))


def test_adapter_sends_bearer_token_when_configured():
    seen: dict[str, str | None] = {}

    def capture(request):
        seen["auth"] = request.headers.get("Authorization")
        return httpx.Response(200, json={"tasks": []})

    adapter = AIFactoryAdapter("http://x", token="sekret", transport=httpx.MockTransport(capture))
    adapter.list_items()
    assert seen["auth"] == "Bearer sekret"


def test_adapter_sends_no_auth_header_without_token():
    seen: dict[str, str | None] = {}

    def capture(request):
        seen["auth"] = request.headers.get("Authorization")
        return httpx.Response(200, json={"tasks": []})

    AIFactoryAdapter("http://x", transport=httpx.MockTransport(capture)).list_items()
    assert seen["auth"] is None


def test_pfactory_hits_plan_sessions_path_and_reads_sessions_envelope():
    seen: dict[str, str] = {}

    def capture(request):
        seen["path"] = request.url.path
        return httpx.Response(
            200,
            json={
                "sessions": [
                    {
                        "session_id": "s1",
                        "board_state": "human_review",
                        "correlation_key": "o/r#42",
                        "title": "Login plan",
                    }
                ]
            },
        )

    items = PFactoryAdapter("http://x", transport=httpx.MockTransport(capture)).list_items()
    assert seen["path"] == "/api/plan/sessions"  # not the old /api/plans (404)
    assert len(items) == 1  # {"sessions": [...]} envelope is unwrapped
    assert items[0].correlation_key == "o/r#42"
    assert items[0].task_id == "s1"
    assert items[0].status == "human_review"


def test_probe_online_on_200():
    p = AIFactoryAdapter("http://x", transport=_transport({"tasks": []})).probe()
    assert p.online is True and p.status == "online"


@pytest.mark.parametrize("code", [401, 403])
@pytest.mark.parametrize(
    ("adapter_cls", "service"),
    [(AIFactoryAdapter, "AIFACTORY"), (PFactoryAdapter, "PFACTORY"), (TFactoryAdapter, "TFACTORY")],
)
def test_probe_unauthorized_on_401_403(code, adapter_cls, service):
    # A reachable upstream that rejects us must NOT read as online.
    p = adapter_cls("http://x", transport=_transport({}, status=code)).probe()
    assert p.online is False and p.status == "unauthorized"
    assert f"CFACTORY_{service}_TOKEN or CFACTORY_UPSTREAM_TOKEN" in (p.detail or "")


def test_probe_error_on_500():
    p = AIFactoryAdapter("http://x", transport=_transport({}, status=500)).probe()
    assert p.online is False and p.status == "error"


def test_probe_offline_on_connect_error():
    def boom(request):
        raise httpx.ConnectError("connection refused", request=request)

    p = AIFactoryAdapter("http://x", transport=httpx.MockTransport(boom)).probe()
    assert p.online is False and p.status == "offline"


def test_aifactory_normalizes_and_extracts_issue_key():
    payload = {
        "tasks": [
            {
                "id": "t1",
                "status": "coding",
                "phase": "code",
                "correlation_key": "o/r#42",
                "title": "Login",
            }
        ]
    }
    adapter = AIFactoryAdapter("http://x", transport=_transport(payload))
    items = adapter.list_items()
    assert len(items) == 1
    it = items[0]
    assert it.correlation_key == "o/r#42"  # the producer's key
    assert it.service is Service.AIFACTORY
    assert it.task_id == "t1"
    assert it.status == "coding"
    assert it.phase == "code"


def test_aifactory_carries_question_and_reason_to_state():
    # The frozen AIFactory contract (Factory#3906), copied verbatim from AIFactory's
    # tests/fixtures/questions_api.json.
    contract = json.loads(
        (Path(__file__).parent / "fixtures" / "aifactory_questions_api.json").read_text()
    )
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path.endswith("/questions"):
            return httpx.Response(200, json=contract["list"]["response"]["body"])
        # Shaped like AIFactory's Task model (routes/task_models.py): it carries
        # project_id and no slug.
        return httpx.Response(
            200,
            json={
                "tasks": [
                    {
                        "id": "p1:042-export-csv",
                        "spec_id": "042-export-csv",
                        "project_id": "p1",
                        "status": "human_review",
                        "review_reason": "needs_input",
                    }
                ]
            },
        )

    item = AIFactoryAdapter("http://x", transport=httpx.MockTransport(handler)).list_items()[0]
    state = item.to_state()
    assert paths == ["/api/tasks", "/api/tasks/p1:042-export-csv/questions"]
    assert state.extra["reviewReason"] == "needs_input"
    question = state.extra["question"]
    assert question["id"] == "q-3f9a1c7e20b4"
    assert question["question"].startswith("The plan says dates are UTC")
    assert question["choices"] == ["UTC", "Local time"]
    assert "answer" not in question
    assert state.extra["project_slug"] == "p1"


def _paused_row(reason, questions_response):
    def handler(_request):
        return questions_response

    adapter = AIFactoryAdapter("http://x", transport=httpx.MockTransport(handler))
    return adapter._normalize({"id": "t1", "status": "human_review", "reviewReason": reason})


def test_non_json_questions_body_keeps_the_pause():
    item = _paused_row("needs_input", httpx.Response(200, text="<html>"))
    assert item.review_reason == "needs_input"
    assert item.question is None


@pytest.mark.parametrize(
    ("reason", "expected"), [("approval_rejected", "q-no"), ("needs_input", "q-open")]
)
def test_question_matching_the_pause_reason_wins(reason, expected):
    questions = [{"id": "q-open", "status": "open"}, {"id": "q-no", "status": "rejected"}]
    if reason == "needs_input":
        questions.reverse()
    item = _paused_row(reason, httpx.Response(200, json={"questions": questions}))
    assert item.question["id"] == expected


def test_open_question_is_not_shown_as_the_rejected_one():
    body = {"questions": [{"id": "q-open", "status": "open"}]}
    item = _paused_row("approval_rejected", httpx.Response(200, json=body))
    assert item.question is None


def test_question_arriving_without_status_change_updates_snapshot(store):
    adapter = AIFactoryAdapter("http://x", transport=_transport({"tasks": []}))
    first = adapter._normalize({"id": "t1", "status": "human_review"})
    store.upsert_snapshot("t1", Service.AIFACTORY, first.to_state())
    paused = adapter._normalize(
        {"id": "t1", "status": "human_review", "reviewReason": "approval_rejected"}
    )
    store.upsert_snapshot("t1", Service.AIFACTORY, paused.to_state())
    assert store.get("t1").aifactory.extra["reviewReason"] == "approval_rejected"


def test_event_annotations_do_not_follow_a_new_task_on_the_key(store):
    adapter = AIFactoryAdapter("http://x", transport=_transport({"tasks": []}))

    def poll(task_id):
        row = {"id": task_id, "status": "human_review", "correlation_key": "k"}
        store.upsert_snapshot("k", Service.AIFACTORY, adapter._normalize(row).to_state())
        return store.get("k").aifactory

    annotated = poll("t1")
    annotated.extra["injection_scan"] = {"verdict": "flagged"}
    store.upsert_snapshot("k", Service.AIFACTORY, annotated)
    assert "injection_scan" in poll("t1").extra
    assert "injection_scan" not in poll("t2").extra


def test_pfactory_accepts_bare_list_and_board_state():
    payload = [
        {
            "session_id": "s1",
            "board_state": "human_review",
            "correlation_key": "o/r#42",
            "title": "Login plan",
        }
    ]
    items = PFactoryAdapter("http://x", transport=_transport(payload)).list_items()
    assert items[0].correlation_key == "o/r#42"
    assert items[0].task_id == "s1"
    assert items[0].status == "human_review"
    assert items[0].phase == "plan"


def test_tfactory_reads_nested_provenance():
    payload = {
        "items": [
            {
                "spec_id": "spec1",
                "status": "triaged",
                "phase": "test",
                "correlation_key": "o/r#42",
            }
        ]
    }
    items = TFactoryAdapter("http://x", transport=_transport(payload)).list_items()
    assert items[0].correlation_key == "o/r#42"
    assert items[0].task_id == "spec1"


def test_tfactory_lists_from_tfactory_tasks_endpoint():
    # The TEST stage lives under /api/tfactory/tasks, not the generic /api/tasks
    # (empty for verification runs). Guards the regression that left the cockpit's
    # TEST column permanently empty.
    assert TFactoryAdapter.list_path == "/api/tfactory/tasks"


def test_correlation_key_falls_back_to_task_id_when_no_issue():
    # A bare issue number is no longer a key: only the producer's correlation_key is.
    payload = {"tasks": [{"id": "t9", "status": "done", "metadata": {"githubIssueNumber": 42}}]}
    items = AIFactoryAdapter("http://x", transport=_transport(payload)).list_items()
    assert items[0].correlation_key == "t9"


def test_http_error_raises_adapter_error():
    adapter = AIFactoryAdapter("http://x", transport=_transport({"e": 1}, status=500))
    with pytest.raises(AdapterError):
        adapter.list_items()


def test_hydrate_threads_services_by_correlation_key(store):
    pf = PFactoryAdapter(
        "http://x",
        transport=_transport(
            [
                {
                    "session_id": "s1",
                    "board_state": "done",
                    "correlation_key": "o/r#42",
                    "title": "Login",
                }
            ]
        ),
    )
    ai = AIFactoryAdapter(
        "http://x",
        transport=_transport(
            {"tasks": [{"id": "t1", "status": "coding", "correlation_key": "o/r#42"}]}
        ),
    )

    n = hydrate(store, pf.list_items()) + hydrate(store, ai.list_items())
    assert n == 2

    wi = store.get("o/r#42")
    assert wi is not None
    assert wi.pfactory.status == "done"
    assert wi.aifactory.status == "coding"
    assert wi.title == "Login"  # set from the first item that carried one
    assert wi.timeline == []  # snapshots don't append events


def test_pfactory_adapter_carries_the_review_verdict():
    """The polled session row is how PFactory state actually reaches the cockpit (#245)."""
    row = {
        "session_id": "027-money-safe-vat-quote-endpoint",
        "board_state": "human_review",
        "gates_passed": False,
        "review": {
            "gates_passed": False,
            "threshold": 0.75,
            "aggregate_score": 0.94,
            "lenses": [{"lens": "security", "score": 0.70, "findings": [{"title": "No auth"}]}],
        },
    }
    item = PFactoryAdapter("http://x")._normalize(row)
    assert item is not None
    assert item.review["gates_passed"] is False
    # and it must survive the hop into the slice the cockpit reads
    assert item.to_state().extra["review"]["lenses"][0]["lens"] == "security"


def test_pfactory_adapter_synthesises_a_block_from_the_bare_boolean():
    """An older PFactory sends only `gates_passed`; that must still disable Approve."""
    item = PFactoryAdapter("http://x")._normalize(
        {"session_id": "s", "board_state": "human_review", "gates_passed": False}
    )
    assert item is not None
    assert item.review == {"gates_passed": False}


def test_pfactory_adapter_leaves_a_passing_or_unreviewed_session_alone():
    a = PFactoryAdapter("http://x")._normalize(
        {"session_id": "s", "board_state": "human_review", "gates_passed": True}
    )
    assert a is not None and a.review is None and a.to_state().extra == {}

    b = PFactoryAdapter("http://x")._normalize({"session_id": "s", "board_state": "draft"})
    assert b is not None and b.review is None


# --------------------------------------------------------------------------
# A refusal is not an outage (AIFactory#1126).
#
# AIFactory is translating handlers that returned {"success": false} inside an
# HTTP 200 into an honest 409 (#460). Without the branch these tests cover,
# raise_for_status turns every converted handler into a plain AdapterError,
# which the Services view renders as OFFLINE — swapping a failure disguised as
# success for a failure disguised as an outage, which sends the operator to the
# wrong system entirely.
# --------------------------------------------------------------------------


def test_409_is_a_refusal_not_a_generic_adapter_error():
    """The upstream ANSWERED. That must be distinguishable from unreachable."""
    from cfactory.adapters.base import AdapterRefusalError

    adapter = AIFactoryAdapter(
        "http://x",
        transport=httpx.MockTransport(
            lambda r: httpx.Response(409, json={"success": False, "error": "branch is dirty"})
        ),
    )
    try:
        adapter.list_items()
    except AdapterRefusalError as exc:
        assert exc.detail == "branch is dirty", exc.detail
        assert "refused (409)" in str(exc)
    else:  # pragma: no cover - the assertion is the point
        raise AssertionError("409 did not raise AdapterRefusalError")


def test_refusal_is_still_an_adapter_error_so_existing_callers_do_not_break():
    """Subclass on purpose: the eight existing `except AdapterError` sites keep working."""
    from cfactory.adapters.base import AdapterError, AdapterRefusalError

    assert issubclass(AdapterRefusalError, AdapterError)


def test_a_real_outage_is_still_an_outage_not_a_refusal():
    """The other direction. A test that only proves 409 raises the new type would
    pass just as happily against code that raised it for everything."""
    from cfactory.adapters.base import AdapterError, AdapterRefusalError

    adapter = AIFactoryAdapter(
        "http://x",
        transport=httpx.MockTransport(lambda r: httpx.Response(503, text="upstream down")),
    )
    try:
        adapter.list_items()
    except AdapterRefusalError:  # pragma: no cover - this is the failure
        raise AssertionError("503 was misreported as a refusal")
    except AdapterError:
        pass
    else:  # pragma: no cover
        raise AssertionError("503 raised nothing")


def test_a_structured_upstream_error_is_coerced_to_str():
    """`.detail` is annotated `str | None`; an upstream may answer with a dict."""
    from cfactory.adapters.base import AdapterRefusalError

    adapter = AIFactoryAdapter(
        "http://x",
        transport=httpx.MockTransport(
            lambda r: httpx.Response(409, json={"success": False, "error": {"code": 7}})
        ),
    )
    try:
        adapter.list_items()
    except AdapterRefusalError as exc:
        assert isinstance(exc.detail, str), type(exc.detail)
        assert "7" in exc.detail
    else:  # pragma: no cover
        raise AssertionError("409 did not raise")


def test_build_adapters_carry_their_own_token():
    from cfactory.adapters import build_adapters
    from cfactory.config import Settings

    s = Settings(
        upstream_token="shared", pfactory_token="p", aifactory_token="a", tfactory_token="t"
    )
    tokens = {type(a): a._client.headers.get("Authorization") for a in build_adapters(s)}
    assert tokens == {
        PFactoryAdapter: "Bearer p",
        AIFactoryAdapter: "Bearer a",
        TFactoryAdapter: "Bearer t",
    }
