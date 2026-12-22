"""API tests for the WorkItem read endpoints (#6)."""

from __future__ import annotations


def _post(client, key, service, status):
    return client.post(
        "/api/events",
        json={
            "correlation_key": key,
            "service": service,
            "task_id": f"{service}-t",
            "status": status,
            "phase": service,
            "updated_at": "2026-06-04T12:00:00Z",
        },
    )


def test_events_persist_and_list(client):
    _post(client, "100", "pfactory", "planned")
    _post(client, "100", "aifactory", "coding")
    _post(client, "200", "tfactory", "triaged")

    resp = client.get("/api/workitems")
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 2
    keys = {item["correlation_key"] for item in body["items"]}
    assert keys == {"100", "200"}


def test_get_single_workitem(client):
    _post(client, "100", "pfactory", "planned")
    _post(client, "100", "tfactory", "triaged")

    resp = client.get("/api/workitems/100")
    assert resp.status_code == 200
    wi = resp.json()
    assert wi["pfactory"]["status"] == "planned"
    assert wi["tfactory"]["status"] == "triaged"
    assert len(wi["timeline"]) == 2


def test_get_missing_workitem_404(client):
    resp = client.get("/api/workitems/does-not-exist")
    assert resp.status_code == 404


# --- correlation keys with a slash, e.g. owner/repo#n (#603) ---------------
# Never write a raw "#" in a URL here: the client would treat it as a fragment.


def _no_adapters(client):
    from cfactory.app import adapters_dep

    client.app.dependency_overrides[adapters_dep] = lambda: []


def test_slash_key_detail_timeline_process(client):
    _post(client, "o/r#5", "aifactory", "coding")

    resp = client.get("/api/workitems/o%2Fr%235")
    assert resp.status_code == 200
    assert resp.json()["correlation_key"] == "o/r#5"

    resp = client.get("/api/workitems/o%2Fr%235/timeline")
    assert resp.status_code == 200
    assert resp.json()["correlation_key"] == "o/r#5"
    assert resp.json()["event_count"] == 1

    _no_adapters(client)
    resp = client.get("/api/workitems/o%2Fr%235/process")
    assert resp.status_code == 200
    assert resp.json()["correlation_key"] == "o/r#5"
    # A missing work item also answers 200 and echoes the key; task_id proves the lookup.
    assert resp.json()["task_id"] == "aifactory-t"


def test_slash_key_task_routes(client):
    _post(client, "o/r#5", "aifactory", "coding")

    resp = client.get("/api/tasks/o%2Fr%235/worker-progress")
    assert resp.status_code == 200
    assert resp.json()["correlation_key"] == "o/r#5"

    resp = client.get("/api/tasks/o%2Fr%235/cost-routing")
    assert resp.status_code == 200
    assert resp.json()["correlation_key"] == "o/r#5"


def test_slash_key_evidence_reaches_handler(client):
    _post(client, "o/r#5", "tfactory", "passed")
    _no_adapters(client)

    # 503 is only reachable after the handler found the work item's TFactory task.
    resp = client.get("/api/workitems/o%2Fr%235/evidence/screenshots/a.png")
    assert resp.status_code == 503
    assert resp.json()["detail"] == "tfactory adapter unavailable"

    resp = client.get("/api/workitems/nope%2Fr%235/evidence/screenshots/a.png")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "no tfactory spec for work item"


def test_evidence_named_like_a_suffix_route_not_swallowed(client):
    _post(client, "100", "tfactory", "passed")
    _post(client, "o/r#5", "tfactory", "passed")
    _no_adapters(client)

    for url in (
        "/api/workitems/100/evidence/screenshots/timeline",
        "/api/workitems/100/evidence/videos/process",
        "/api/workitems/o%2Fr%235/evidence/screenshots/timeline",
    ):
        resp = client.get(url)
        assert resp.status_code == 503, url
        assert resp.json()["detail"] == "tfactory adapter unavailable"


def test_plain_key_suffix_routes_not_swallowed(client):
    _post(client, "100", "aifactory", "coding")

    resp = client.get("/api/workitems/100/timeline")
    assert resp.status_code == 200
    assert resp.json()["event_count"] == 1
    assert resp.json()["correlation_key"] == "100"

    assert client.get("/api/workitems/100").status_code == 200


def test_slash_key_decoded_form(client):
    _post(client, "o/r#5", "aifactory", "coding")

    resp = client.get("/api/workitems/o/r%235/timeline")
    assert resp.status_code == 200
    assert resp.json()["correlation_key"] == "o/r#5"
