"""Tests for the upstream WebSocket subscriber (#10)."""

from __future__ import annotations

import asyncio
import json

import pytest
from cfactory import progress, upstream_ws
from cfactory.config import Settings
from cfactory.models import Service
from cfactory.upstream_ws import handle_message, parse_upstream_message
from cfactory.ws import ConnectionManager


def test_parse_valid_message():
    raw = json.dumps(
        {
            "correlation_key": "55",
            "task_id": "t1",
            "status": "coding",
            "phase": "code",
            "updated_at": "2026-06-04T12:00:00+00:00",
        }
    )
    ev = parse_upstream_message(Service.AIFACTORY, raw)
    assert ev is not None
    assert ev.correlation_key == "55"
    assert ev.service is Service.AIFACTORY
    assert ev.status == "coding"


def test_parse_keys_an_issue_only_message_on_its_task_id_and_defaults_timestamp():
    # #486: an issue number is not a correlation key; the task id is.
    raw = json.dumps({"metadata": {"githubIssueNumber": 7}, "id": "t9", "board_state": "done"})
    ev = parse_upstream_message(Service.PFACTORY, raw)
    assert ev is not None
    assert ev.correlation_key == "t9"
    assert ev.status == "done"
    assert ev.updated_at is not None  # defaulted


@pytest.mark.parametrize(
    "msg",
    [
        {"correlationKey": "o/r#7", "id": "t9", "githubIssueNumber": 7, "status": "coding"},
        {
            "type": "task",
            "payload": {"correlationKey": "o/r#7", "taskId": "t9", "status": "coding"},
        },
    ],
)
def test_parse_takes_the_camelcase_correlation_key(msg):
    ev = parse_upstream_message(Service.AIFACTORY, json.dumps(msg))
    assert ev is not None
    assert ev.correlation_key == "o/r#7"


def test_parse_rejects_garbage():
    assert parse_upstream_message(Service.TFACTORY, "not json") is None
    assert parse_upstream_message(Service.TFACTORY, json.dumps([1, 2])) is None
    assert parse_upstream_message(Service.TFACTORY, json.dumps({"only": "noise"})) is None


@pytest.mark.asyncio
async def test_handle_message_persists_and_returns_event(store):
    raw = json.dumps(
        {
            "correlation_key": "55",
            "task_id": "t1",
            "status": "coding",
            "updated_at": "2026-06-04T12:00:00+00:00",
        }
    )
    ev = await handle_message(Service.AIFACTORY, raw, store, ConnectionManager())

    assert ev is not None and ev.correlation_key == "55"
    wi = store.get("55")
    assert wi is not None
    assert wi.aifactory.status == "coding"


def test_upstream_ws_urls_target_ws_events_not_api_ws():
    """The upstream live feed is `/ws/events` on every service — NOT `/api/ws`.

    `/api/ws` is CFactory's OWN cockpit endpoint (routes_ws); PFactory/AIFactory/
    TFactory serve their live feed at `/ws/events` (server/websockets/events.py).
    Dialing `/api/ws` upstream hits no route → Starlette 403s the WS, the cockpit
    gets zero pushed events, and Mission Control looks dead while polling-backed
    task lists still populate. Regression guard for that outage.
    """
    s = Settings(
        pfactory_api_url="http://pf:3105",
        aifactory_api_url="https://ai:3101",
        tfactory_api_url="http://tf:3103/",
    )
    urls = s.upstream_ws_urls()
    assert urls["pfactory"] == "ws://pf:3105/ws/events"
    assert urls["aifactory"] == "wss://ai:3101/ws/events"
    assert urls["tfactory"] == "ws://tf:3103/ws/events"  # trailing slash trimmed
    assert all(u.endswith("/ws/events") for u in urls.values())
    assert not any("/api/ws" in u for u in urls.values())


def test_parse_carries_the_plan_review_block():
    """PFactory reaches the cockpit over this socket, so the verdict must too (#245)."""
    review = {
        "gates_passed": False,
        "threshold": 0.75,
        "aggregate_score": 0.94,
        "lenses": [
            {"lens": "security", "score": 0.70, "findings": [{"title": "No auth criteria"}]}
        ],
    }
    raw = json.dumps(
        {
            "correlation_key": "27",
            "task_id": "027-money-safe-vat-quote-endpoint",
            "status": "human_review",
            "review": review,
        }
    )
    ev = parse_upstream_message(Service.PFACTORY, raw)
    assert ev is not None
    assert ev.review == review
    assert ev.review["gates_passed"] is False


def test_parse_tolerates_a_missing_or_malformed_review():
    """Today's messages carry no review; they must parse exactly as before."""
    base = {"correlation_key": "27", "task_id": "t", "status": "human_review"}

    absent = parse_upstream_message(Service.PFACTORY, json.dumps(base))
    assert absent is not None and absent.review is None

    # A non-dict `review` must not blow up ingestion or reach the model as junk.
    malformed = parse_upstream_message(
        Service.PFACTORY, json.dumps({**base, "review": "gates_passed"})
    )
    assert malformed is not None and malformed.review is None


def test_parses_pfactorys_actual_envelope():
    """PFactory wraps everything as {"type": ..., "payload": {...}} (#285).

    This is the shape `broadcast_event` in PFactory's websockets/events.py puts
    on the wire — nested, and camelCase. The parser only looked for flat
    snake_case keys, so every one of these was discarded and the subscriber
    contributed nothing. Nobody noticed because the polling adapter carries
    PFactory state independently.
    """
    raw = json.dumps(
        {
            "type": "task:status",
            "payload": {
                "taskId": "027-money-safe-vat-quote-endpoint",
                "status": "human_review",
                "correlation_key": "27",
            },
        }
    )
    ev = parse_upstream_message(Service.PFACTORY, raw)
    assert ev is not None, "PFactory's own envelope must parse"
    assert ev.task_id == "027-money-safe-vat-quote-endpoint"
    assert ev.status == "human_review"
    assert ev.correlation_key == "27"


def test_envelope_review_block_also_survives():
    raw = json.dumps(
        {
            "type": "task:status",
            "payload": {
                "taskId": "t",
                "status": "human_review",
                "review": {"gates_passed": False, "threshold": 0.75},
            },
        }
    )
    ev = parse_upstream_message(Service.PFACTORY, raw)
    assert ev is not None and ev.review["gates_passed"] is False


def test_flat_messages_still_win_over_the_envelope():
    """The services that already worked must be unaffected."""
    raw = json.dumps(
        {
            "correlation_key": "55",
            "task_id": "flat",
            "status": "coding",
            "payload": {"taskId": "nested", "status": "ignored"},
        }
    )
    ev = parse_upstream_message(Service.AIFACTORY, raw)
    assert ev is not None
    assert ev.task_id == "flat" and ev.status == "coding"


def test_garbage_is_still_rejected():
    """Accepting a second envelope must not turn the parser into a yes-man."""
    assert parse_upstream_message(Service.PFACTORY, json.dumps({"type": "ping"})) is None
    assert parse_upstream_message(Service.PFACTORY, json.dumps({"payload": {}})) is None
    assert parse_upstream_message(Service.PFACTORY, "not json") is None


@pytest.mark.asyncio
async def test_start_subscribers_passes_each_service_its_own_header(monkeypatch, store):
    seen: dict[str, dict[str, str]] = {}

    async def fake_subscribe(service, *_a, headers=None, **_k):
        seen[service.value] = headers

    monkeypatch.setattr(upstream_ws, "subscribe", fake_subscribe)
    settings = Settings(upstream_token="shared", pfactory_token="p", aifactory_token="a")  # noqa: S106
    tasks = upstream_ws.start_subscribers(store, ConnectionManager(), settings)
    await asyncio.gather(*tasks)
    assert seen == {
        "pfactory": {"Authorization": "Bearer p"},
        "aifactory": {"Authorization": "Bearer a"},
        "tfactory": {"Authorization": "Bearer shared"},
    }


def test_extra_tokens_parse_dedupe_and_drop_primary():
    s = Settings(aifactory_token="p", aifactory_org_tokens=" a, b ,a,,p ")  # noqa: S106
    assert s.extra_tokens_for("aifactory") == ["a", "b"]
    assert s.extra_tokens_for("tfactory") == []


@pytest.mark.asyncio
async def test_extra_org_tokens_open_extra_sockets(monkeypatch, store):
    calls: list[tuple[str, str, dict[str, str]]] = []

    async def fake_subscribe(service, url, *_a, headers=None, **_k):
        calls.append((service.value, url, headers))

    monkeypatch.setattr(upstream_ws, "subscribe", fake_subscribe)
    base = Settings(aifactory_token="p")  # noqa: S106
    tasks = upstream_ws.start_subscribers(store, ConnectionManager(), base)
    await asyncio.gather(*tasks)
    assert len(calls) == 3  # default: one per service

    calls.clear()
    s = Settings(aifactory_token="p", aifactory_org_tokens="x,y")  # noqa: S106
    await asyncio.gather(*upstream_ws.start_subscribers(store, ConnectionManager(), s))
    ai = [(u, h) for svc, u, h in calls if svc == "aifactory"]
    assert len(ai) == 3 and len({u for u, _ in ai}) == 1
    assert sorted(h["Authorization"] for _, h in ai) == ["Bearer p", "Bearer x", "Bearer y"]
    assert len(calls) == 5


def test_poll_reconciles_with_extra_org_tokens_unless_one_is_down(monkeypatch, store):
    """#517: extra orgs are listed too; a failed extra listing skips reconcile."""
    calls = []
    monkeypatch.setattr(store, "reconcile_snapshot", lambda *a: calls.append(a) or 0)

    class A:
        service = Service.AIFACTORY
        down = False

        def list_items(self):
            if self.down:
                raise progress.AdapterError("org down")
            return []

        def with_token(self, token):
            sibling = A()
            sibling.down = self.down_extra
            return sibling

        def close(self):
            pass

    monkeypatch.setattr(progress, "get_settings", lambda: Settings(aifactory_org_tokens="x"))
    for down_extra, expected in ((False, 1), (True, 0)):
        calls.clear()
        a = A()
        a.down_extra = down_extra
        progress.poll_progress_once(progress.LiveProgressHub(), [a], store)
        assert len(calls) == expected


def test_org_tokens_accept_a_tenant_binding():
    s = Settings(aifactory_token="p", aifactory_org_tokens="acme=x, y,=z,w=p")  # noqa: S106
    assert s.extra_org_bindings_for("aifactory") == [("acme", "x"), (None, "y"), (None, "z")]
    assert s.extra_tokens_for("aifactory") == ["x", "y", "z"]


class _FakeWS:
    def __init__(self):
        self.sent: list[dict] = []

    async def send_json(self, msg):
        self.sent.append(msg)


@pytest.mark.asyncio
@pytest.mark.parametrize(("multi", "a_gets"), [(True, 0), (False, 1)])
async def test_bound_org_event_is_scoped_and_only_pushed_to_its_tenant(
    monkeypatch, store, multi, a_gets
):
    """#517: a tenant-bound socket's event is stored and broadcast for that tenant only."""
    monkeypatch.setattr(upstream_ws, "get_settings", lambda: Settings(multi_tenant=multi))
    mgr = ConnectionManager()
    a, b = _FakeWS(), _FakeWS()
    mgr._active[a], mgr._active[b] = "a", "b"
    raw = json.dumps({"correlation_key": "9", "task_id": "t", "status": "coding"})

    await handle_message(Service.AIFACTORY, raw, store, mgr, tenant="b")

    assert len(a.sent) == a_gets
    assert len(b.sent) == 1
    assert (store.scoped("b").get("9") is not None) is multi
    assert store.scoped("a").get("9") is None


@pytest.mark.asyncio
async def test_an_overtaken_relay_message_writes_the_card_again(store, monkeypatch):
    """TFactory#1718: the newer result is stored while the older one's card write runs."""
    seen = []

    def overtaken(_cards, item, **_kwargs):
        seen.append(item.aifactory.status)
        if len(seen) == 1:
            newer = {"correlation_key": "55", "task_id": "t1", "status": "done"}
            store.upsert_from_event(parse_upstream_message(Service.AIFACTORY, json.dumps(newer)))

    monkeypatch.setattr(upstream_ws, "apply_status", overtaken)
    monkeypatch.setattr(upstream_ws, "get_cards_store", lambda: None)
    monkeypatch.setattr(upstream_ws, "get_audit_store", lambda: None)
    raw = {"correlation_key": "55", "task_id": "t1", "status": "coding"}

    await handle_message(Service.AIFACTORY, json.dumps(raw), store, ConnectionManager())

    assert seen == ["coding", "done"]
