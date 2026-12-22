"""Issue state changes require confirmation and leave a revisioned audit trail."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from typing import cast
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
import pytest
from cfactory import cards, enterprise, git_providers, github_sync, issue_import, mcp
from cfactory.access import CardAccess, card_access_dep
from cfactory.api_deps import action_transport_dep, audit_dep, cards_store_dep
from cfactory.app import create_app
from cfactory.audit import AuditStore
from cfactory.auth import KeyStore, keystore_dep
from cfactory.cards import Card, CardCreate, CardRow, CardStore, IssueCreateTarget, IssueState
from cfactory.config import Settings
from cfactory.git_connections import (
    GitConnectionCreate,
    GitConnectionUpdate,
    GitRepositoryCreate,
    GitRepositoryUpdate,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from runners.github.providers.gitlab_provider import GitLabProvider
from sqlalchemy import select

_ISSUE_REF = "acme/widgets#42"
_CARD = "/api/cards/WIDGET"
_ACTION = f"{_CARD}/actions/issue-state"
_PENDING = "/api/tenants/default/cards/issue-state-pending"
_WRITER = {"Authorization": "Bearer write-key"}
_READER = {"Authorization": "Bearer read-key"}
_POSSIBLE_DUPLICATE = "possible duplicate: check the issue tracker"
_PROVIDER_TOKEN = "fake-provider-key"  # noqa: S105 — fake provider credential


@dataclass
class Board:
    client: TestClient
    store: CardStore
    audit: AuditStore
    issue_state: str = "open"
    reject: bool = False
    before_write: Callable[[], None] = lambda: None
    requests: list[httpx.Request] = field(default_factory=list)

    def provider(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.url.path == "/repos/acme/widgets/issues/42"
        if request.method == "PATCH":
            self.before_write()
            if self.reject:
                return httpx.Response(403)
            self.issue_state = json.loads(request.content)["state"]
        else:
            assert request.method == "GET"
        return httpx.Response(
            200, json={"number": 42, "state": self.issue_state, "title": "Upstream title"}
        )

    def card(self) -> Card:
        card = self.store.get("WIDGET")
        assert card is not None
        return card

    def move(self, status: str) -> httpx.Response:
        response: httpx.Response = self.client.patch(
            _CARD, json={"status": status}, headers=_WRITER
        )
        assert response.status_code == 200, response.text
        return response

    def confirm(self, wanted: IssueState) -> httpx.Response:
        response: httpx.Response = self.client.post(
            _ACTION, json={"wanted": wanted}, headers=_WRITER
        )
        return response


@pytest.fixture
def board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Board:
    settings = Settings(
        github_token=_PROVIDER_TOKEN,
        github_repo="acme/widgets",
    )
    monkeypatch.setattr(cards, "get_settings", lambda: settings)
    monkeypatch.setattr(github_sync, "get_settings", lambda: settings)
    monkeypatch.setattr(mcp, "get_settings", lambda: settings)
    monkeypatch.setattr(enterprise, "oidc_actor", lambda *_args: "alice")
    keys = KeyStore({"write-key": {"read", "write"}, "read-key": {"read"}})
    store = CardStore(f"sqlite:///{tmp_path / 'cards.db'}")
    audit = AuditStore(f"sqlite:///{tmp_path / 'audit.db'}", hmac_secret="test-audit")  # noqa: S106
    store.create(
        CardCreate(card_key="WIDGET", title="Widget", issue_ref=_ISSUE_REF, status="in_progress"),
        project_id="widgets",
    )
    app = create_app()
    env = Board(TestClient(app), store, audit)
    transport = httpx.MockTransport(env.provider)
    app.dependency_overrides.update(
        {
            cards_store_dep: lambda: store,
            audit_dep: lambda: audit,
            keystore_dep: lambda: keys,
            action_transport_dep: lambda: transport,
        }
    )
    monkeypatch.setattr(mcp, "cards_store_dep", lambda _tenant=None: store)
    monkeypatch.setattr(mcp, "get_audit_store", lambda: audit)
    monkeypatch.setattr(mcp, "get_keystore", lambda: keys)
    monkeypatch.setattr(mcp, "action_transport_dep", lambda: transport)
    return env


def test_moves_only_record_intents_and_confirmation_closes_and_reopens(board: Board) -> None:
    response = board.move("done")
    assert board.card().issue_intent == ("closed", 1)
    assert "issue_state_wanted" not in response.json()
    board.move("in_progress")
    board.move("done")
    assert board.card().issue_intent == ("closed", 3)
    assert board.requests == []
    assert board.client.get(_PENDING, headers=_READER).json() == {
        "pending": [{"card_key": "WIDGET", "wanted": "closed", "issue_ref": _ISSUE_REF}],
    }

    assert board.confirm("closed").json() == {"ok": True, "error": None}
    assert board.issue_state == board.card().issue_state == "closed"
    assert board.card().issue_intent == (None, 3)
    assert [request.method for request in board.requests] == ["GET", "PATCH"]
    entry = board.audit.list()[0]
    assert (entry.actor, entry.kind, entry.correlation_key, entry.target_service, entry.ok) == (
        "alice",
        "close_issue",
        "WIDGET",
        "github",
        True,
    )
    assert parse_qs(urlsplit(entry.endpoint).query) == {"issue_ref": [_ISSUE_REF]}

    board.move("in_progress")
    assert board.card().issue_intent == ("open", 4)
    assert [request.method for request in board.requests] == ["GET", "PATCH"]
    assert board.confirm("open").json() == {"ok": True, "error": None}
    assert board.issue_state == board.card().issue_state == "open"
    assert board.audit.list()[0].kind == "reopen_issue"
    assert board.audit.verify() == []


def test_matching_state_clears_without_a_provider_write(board: Board) -> None:
    board.move("done")
    board.issue_state = "closed"
    assert board.confirm("closed").json()["ok"] is True
    assert [request.method for request in board.requests] == ["GET"]
    assert board.card().issue_intent == (None, 1)
    assert board.audit.list()[0].ok


def test_conflicts_and_write_scope_never_contact_provider(board: Board) -> None:
    response = board.confirm("closed")
    assert (response.status_code, response.json()) == (409, {"detail": "no_pending_issue_state"})
    board.move("done")
    response = board.confirm("open")
    assert (response.status_code, response.json()) == (409, {"detail": "issue_state_changed"})
    assert board.client.post(_ACTION, json={"wanted": "closed"}, headers=_READER).status_code == 403
    assert board.requests == []


def test_failure_keeps_intent_and_mirror_preserves_status_and_error(board: Board) -> None:
    board.move("done")
    board.reject = True
    result = board.confirm("closed").json()
    assert result["ok"] is False
    assert "reference" in result["error"]
    assert board.card().issue_intent == ("closed", 1)
    assert board.audit.list()[0].ok is False

    synced = board.client.post(f"{_CARD}/sync-github", headers=_WRITER).json()
    assert synced["sync"]["ok"] is True
    assert board.card().title == "Upstream title"
    assert board.card().status == "done"
    assert board.card().github_sync_error == result["error"]
    assert board.card().issue_intent == ("closed", 1)

    board.reject = False
    assert board.confirm("closed").json() == {"ok": True, "error": None}
    assert board.card().github_sync_error is None


def test_late_delivery_cannot_clear_newer_intent(board: Board) -> None:
    writing = Event()
    release = Event()

    def wait_for_new_intent() -> None:
        writing.set()
        assert release.wait(timeout=5)

    board.move("done")
    board.before_write = wait_for_new_intent
    with ThreadPoolExecutor(max_workers=1) as pool:
        closing = pool.submit(board.confirm, "closed")
        try:
            assert writing.wait(timeout=5)
            board.move("in_progress")
            assert board.card().issue_intent == ("open", 2)
        finally:
            release.set()
        assert closing.result(timeout=5).json() == {"ok": True, "error": None}
    assert board.card().issue_intent == ("open", 2)
    assert board.card().status == "in_progress"
    assert board.confirm("open").json()["ok"] is True
    assert board.issue_state == "open"


def test_mcp_move_only_records_intent(board: Board) -> None:
    response = board.client.post(
        "/mcp",
        headers=_WRITER,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "cfactory_move_card",
                "arguments": {"card_key": "WIDGET", "status": "done"},
            },
        },
    )
    assert response.status_code == 200, response.text
    assert "result" in response.json(), response.text
    assert board.card().issue_intent == ("closed", 1)
    assert board.requests == []


@pytest.mark.parametrize("role", [None, "viewer"])
def test_project_role_and_pending_visibility(board: Board, role: str | None) -> None:
    board.move("done")
    board.store.scoped("other").create(
        CardCreate(card_key="OTHER", title="Other", issue_ref=_ISSUE_REF), project_id="widgets"
    )
    board.store.scoped("other").update("OTHER", {"issue_state_wanted": "closed"})
    cast(FastAPI, board.client.app).dependency_overrides[card_access_dep] = lambda: CardAccess(
        mode="grants", roles={"widgets": "viewer"} if role else {}
    )
    expected = [{"card_key": "WIDGET", "wanted": "closed", "issue_ref": _ISSUE_REF}] if role else []
    assert board.client.get(_PENDING, headers=_READER).json() == {"pending": expected}
    assert (
        board.client.get(_PENDING.replace("default", "other"), headers=_READER).status_code == 403
    )
    assert board.confirm("closed").status_code == (403 if role else 404)
    assert board.requests == []


def test_unsupported_provider_keeps_pending_intent(
    board: Board, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(git_provider="azure_devops")
    monkeypatch.setattr(cards, "get_settings", lambda: settings)
    board.move("done")
    result = board.confirm("closed").json()
    assert result["ok"] is False
    assert "unsupported" in result["error"]
    assert board.card().github_sync_error == result["error"]
    assert board.card().issue_intent == ("closed", 1)
    assert board.requests == []


def _create_attempt(store: CardStore, card: Card) -> tuple[str | None, str | None, datetime | None]:
    with store._session() as session:
        row = session.execute(
            select(
                CardRow.issue_create_attempt,
                CardRow.issue_create_target,
                CardRow.issue_create_started_at,
            ).where(CardRow.tenant_id == card.tenant_id, CardRow.card_key == card.card_key)
        ).one()
        return row.issue_create_attempt, row.issue_create_target, row.issue_create_started_at


def _age_create_attempt(store: CardStore, card: Card) -> None:
    started_at = datetime.now(UTC) - timedelta(seconds=121)
    assert store.update(card.card_key, {"issue_create_started_at": started_at}) is not None


def test_young_attempt_reports_in_progress_without_calling_provider(board: Board) -> None:
    store = board.store
    card = store.create(CardCreate(title="Still creating"))
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(504)

    transport = httpx.MockTransport(handler)
    assert not github_sync.sync_card(store, card, transport=transport)["ok"]
    attempt = _create_attempt(store, card)
    assert all(attempt)

    result = github_sync.sync_card(store, card, transport=transport)

    assert (result["ok"], result["error"]) == (False, "issue creation in progress")
    pending = store.get(card.card_key)
    assert pending is not None and pending.github_sync_error == "issue creation in progress"
    assert _create_attempt(store, card) == attempt
    assert methods == ["POST"]


def test_lost_create_response_recovers_closed_issue_from_pinned_default(board: Board) -> None:
    store = board.store
    first = store.create_connection(
        GitConnectionCreate(provider="github", base_url="https://first.test")
    )
    second = store.create_connection(
        GitConnectionCreate(provider="github", base_url="https://second.test")
    )
    project = "acme/recovery"
    original = store.create_repository(first.id, GitRepositoryCreate(project=project))
    other = store.create_repository(second.id, GitRepositoryCreate(project=project))
    store.set_default_repository(original.id)
    card = store.create(CardCreate(card_key="LOST", title="Recover me"))
    requests: list[httpx.Request] = []
    body = ""

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal body
        requests.append(request)
        assert request.url.host == "first.test"
        assert request.url.path == f"/repos/{project}/issues"
        if request.method == "POST":
            attempt, encoded, started = _create_attempt(store, card)
            assert attempt and UUID(attempt).version == 4
            assert encoded and started is not None
            target = IssueCreateTarget.model_validate_json(encoded)
            assert (target.connection_id, target.project) == (first.id, project)
            body = json.loads(request.content)["body"]
            assert f"<!-- cfactory-issue-create:{attempt} -->" in body
            assert "`LOST`" in body
            raise httpx.ReadError("response lost", request=request)
        if request.url.params["state"] == "open":
            return httpx.Response(200, json=[{"number": 17, "body": body, "state": "open"}])
        assert request.url.params["state"] == "all"
        assert "since" not in request.url.params
        if request.url.params["page"] == "1":
            return httpx.Response(
                200,
                json=[{"number": 1, "body": "An unrelated issue"}],
                headers={"Link": f'<https://first.test/repos/{project}/issues?page=2>; rel="next"'},
            )
        return httpx.Response(200, json=[{"number": 17, "body": body, "state": "closed"}])

    transport = httpx.MockTransport(handler)
    assert not github_sync.sync_card(store, card, transport=transport)["ok"]
    imported = issue_import.import_issues(
        store,
        settings=Settings(github_token=_PROVIDER_TOKEN, import_comments=False),
        transport=transport,
    )
    assert imported["skipped"] == 1
    assert store.get_by_issue_ref(f"{project}#17") is None
    store.set_default_repository(other.id)
    for patch in ({"repository_id": other.id}, {"issue_ref": "acme/other#1"}):
        response = board.client.patch("/api/cards/LOST", json=patch, headers=_WRITER)
        assert (response.status_code, response.json()) == (409, {"detail": "target_locked"})
    _age_create_attempt(store, card)
    recovered = github_sync.sync_card(store, card, transport=transport)
    assert recovered["ok"] and recovered["created"] is False
    settled = store.get(card.card_key)
    assert settled is not None
    assert (settled.issue_ref, settled.repository_id, settled.github_sync_error) == (
        f"{project}#17",
        original.id,
        None,
    )
    assert settled.description == "_Planned on the CFactory board as `LOST`._"
    assert _create_attempt(store, card) == (None, None, None)
    assert [request.method for request in requests] == ["POST", "GET", "GET", "GET"]


@pytest.mark.parametrize("mode", ["capped", "multiple"])
def test_incomplete_or_ambiguous_recovery_keeps_attempt(
    board: Board, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setattr(git_providers, "_ISSUE_RECOVERY_MAX_PAGES", 1)
    store = board.store
    card = store.create(CardCreate(title="Uncertain issue"))
    methods: list[str] = []
    body = ""

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal body
        methods.append(request.method)
        if request.method == "POST":
            body = json.loads(request.content)["body"]
            return httpx.Response(504)
        if mode == "capped":
            return httpx.Response(
                200,
                json=[{"number": 1, "body": body}],
                headers={"Link": '<https://api.github.com/issues?page=2>; rel="next"'},
            )
        return httpx.Response(200, json=[{"number": number, "body": body} for number in (1, 2)])

    transport = httpx.MockTransport(handler)
    assert not github_sync.sync_card(store, card, transport=transport)["ok"]
    _age_create_attempt(store, card)
    attempt = _create_attempt(store, card)
    assert all(attempt)
    result = github_sync.sync_card(store, card, transport=transport)
    assert (result["ok"], result["error"]) == (False, _POSSIBLE_DUPLICATE)
    assert _create_attempt(store, card) == attempt
    assert methods == ["POST", "GET"]


def test_recovery_does_not_adopt_another_tenants_issue_with_the_same_card_key(board: Board) -> None:
    first = board.store.scoped("first")
    second = board.store.scoped("second")
    data = CardCreate(card_key="SHARED", title="Same title")
    card_a, card_b = first.create(data), second.create(data)
    posts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posts.append(json.loads(request.content)["body"])
            if len(posts) == 3:
                return httpx.Response(201, json={"number": 4, "state": "open"})
            return httpx.Response(504)
        return httpx.Response(200, json=[{"number": 3, "body": posts[0], "state": "open"}])

    transport = httpx.MockTransport(handler)
    assert not github_sync.sync_card(first, card_a, transport=transport)["ok"]
    assert not github_sync.sync_card(second, card_b, transport=transport)["ok"]
    _age_create_attempt(first, card_a)
    _age_create_attempt(second, card_b)
    assert (
        github_sync.sync_card(second, card_b, transport=transport)["issue_ref"] == "acme/widgets#4"
    )
    assert _create_attempt(second, card_b) == (None, None, None)
    assert (
        github_sync.sync_card(first, card_a, transport=transport)["issue_ref"] == "acme/widgets#3"
    )
    assert len(set(posts)) == 3


def test_gitlab_recovery_refuses_single_page_listing(
    board: Board, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(
        git_provider="gitlab",
        github_repo="acme/widgets",
        git_provider_token="test-gitlab-token",  # noqa: S106 — fake provider credential
    )
    store = board.store
    card = store.create(CardCreate(title="GitLab issue"))
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(504)

    monkeypatch.setattr(
        GitLabProvider,
        "_client",
        lambda self: httpx.AsyncClient(
            base_url=self._base_url, transport=httpx.MockTransport(handler)
        ),
    )
    assert not github_sync.sync_card(store, card, settings=settings)["ok"]
    _age_create_attempt(store, card)
    attempt = _create_attempt(store, card)
    assert all(attempt)
    assert github_sync.sync_card(store, card, settings=settings)["error"] == _POSSIBLE_DUPLICATE
    assert _create_attempt(store, card) == attempt
    assert methods == ["POST"]


def test_success_clears_create_attempt_even_with_a_concurrent_retry(board: Board) -> None:
    store = board.store
    card = store.create(CardCreate(title="One create"))
    posting, retrying, release = Event(), Event(), Event()
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if request.method == "GET":
            assert request.url.path.endswith("/issues/19")
            return httpx.Response(200, json={"number": 19, "state": "open"})
        assert all(_create_attempt(store, card))
        posting.set()
        assert release.wait(timeout=5)
        return httpx.Response(201, json={"number": 19, "state": "open"})

    transport = httpx.MockTransport(handler)

    def retry() -> dict[str, object]:
        retrying.set()
        return github_sync.sync_card(store, card, transport=transport)

    with ThreadPoolExecutor(max_workers=2) as pool:
        creating = pool.submit(github_sync.sync_card, store, card, transport=transport)
        try:
            assert posting.wait(timeout=5)
            retry_result = pool.submit(retry)
            assert retrying.wait(timeout=5)
        finally:
            release.set()
        assert creating.result(timeout=5)["created"] is True
        assert retry_result.result(timeout=5)["created"] is False
    current = store.get(card.card_key)
    assert current is not None and current.issue_ref == "acme/widgets#19"
    assert current.github_sync_error is None
    assert _create_attempt(store, card) == (None, None, None)
    assert methods == ["POST", "GET"]


def test_empty_complete_listing_recreates_on_the_pinned_target(board: Board) -> None:
    store = board.store
    first = store.create_connection(
        GitConnectionCreate(provider="github", base_url="https://first.test")
    )
    second = store.create_connection(
        GitConnectionCreate(provider="github", base_url="https://second.test")
    )
    project = "acme/retry"
    original = store.create_repository(first.id, GitRepositoryCreate(project=project))
    other = store.create_repository(second.id, GitRepositoryCreate(project=project))
    store.set_default_repository(original.id)
    card = store.create(CardCreate(title="Retry me"))
    attempts: list[tuple[str | None, str | None, datetime | None]] = []
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        assert request.url.host == "first.test"
        assert request.url.path == f"/repos/{project}/issues"
        if request.method == "GET":
            assert request.url.params["state"] == "all"
            return httpx.Response(200, json=[])
        attempt = _create_attempt(store, card)
        assert all(attempt)
        assert f"<!-- cfactory-issue-create:{attempt[0]} -->" in json.loads(request.content)["body"]
        attempts.append(attempt)
        if len(attempts) == 1:
            return httpx.Response(504)
        return httpx.Response(201, json={"number": 8, "state": "open"})

    transport = httpx.MockTransport(handler)
    assert not github_sync.sync_card(store, card, transport=transport)["ok"]
    store.set_default_repository(other.id)
    _age_create_attempt(store, card)
    result = github_sync.sync_card(store, card, transport=transport)
    assert result["created"] is True
    assert result["issue_ref"] == f"{project}#8"
    assert methods == ["POST", "GET", "POST"]
    assert attempts[0][0] != attempts[1][0]
    assert attempts[0][1] == attempts[1][1]
    assert _create_attempt(store, card) == (None, None, None)


@pytest.mark.parametrize(
    ("status", "cleared"), [(401, True), (422, True), (408, False), (409, False), (429, False)]
)
def test_only_definite_client_errors_clear_create_attempt(
    board: Board, status: int, cleared: bool
) -> None:
    store = board.store
    card = store.create(CardCreate(title="Rejected issue"))
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if len(methods) == 1:
            return httpx.Response(status)
        return httpx.Response(201, json={"number": 7, "state": "open"})

    transport = httpx.MockTransport(handler)
    result = github_sync.sync_card(store, card, transport=transport)
    assert result["ok"] is False
    assert result["error"].startswith("the provider call failed")
    attempt = _create_attempt(store, card)
    if cleared:
        assert attempt == (None, None, None)
        assert github_sync.sync_card(store, card, transport=transport)["created"] is True
        assert methods == ["POST", "POST"]
    else:
        assert all(attempt)
        assert methods == ["POST"]


def test_rest_patch_adopts_pending_issue_and_clears_attempt(board: Board) -> None:
    store = board.store
    connection = store.create_connection(GitConnectionCreate(provider="github"))
    repository = store.create_repository(
        connection.id, GitRepositoryCreate(project="acme/recovery")
    )
    card = store.create(CardCreate(card_key="ADOPT", title="Adopt me", repository_id=repository.id))
    lost = httpx.MockTransport(lambda _request: httpx.Response(504))
    assert not github_sync.sync_card(store, card, transport=lost)["ok"]
    attempt = _create_attempt(store, card)
    assert all(attempt)
    issue = "acme/recovery#9"
    endpoint = "/api/cards/ADOPT"

    denied = board.client.patch(
        endpoint, json={"repository_id": None, "issue_ref": issue}, headers=_WRITER
    )
    assert (denied.status_code, denied.json()) == (409, {"detail": "target_locked"})
    mcp_response = board.client.post(
        "/mcp",
        headers=_WRITER,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "cfactory_update_card",
                "arguments": {"card_key": card.card_key, "issue_ref": issue},
            },
        },
    )
    assert "target_locked" in mcp_response.text
    assert _create_attempt(store, card) == attempt

    adopted = board.client.patch(endpoint, json={"issue_ref": "acme/recovery#009"}, headers=_WRITER)
    assert adopted.status_code == 200
    assert adopted.json()["issue_ref"] == issue
    assert adopted.json()["github_sync_error"] is None
    assert _create_attempt(store, card) == (None, None, None)
    entry = board.audit.list()[0]
    assert (entry.actor, entry.kind, entry.correlation_key, entry.ok) == (
        "alice",
        "update_card",
        card.card_key,
        True,
    )


# ── A pinned target that was deleted (#646) ─────────────────────────────


def _lost_create(board: Board, key: str, project: str = "acme/one") -> tuple[Card, int, int]:
    """A card whose issue create lost its answer; returns it with its connection and repository."""
    store = board.store
    connection = store.create_connection(GitConnectionCreate(provider="github"))
    repository = store.create_repository(connection.id, GitRepositoryCreate(project=project))
    card = store.create(CardCreate(card_key=key, title="Lost", repository_id=repository.id))
    lost = httpx.MockTransport(lambda _request: httpx.Response(504))
    assert not github_sync.sync_card(store, card, transport=lost)["ok"]
    assert all(_create_attempt(store, card))
    return card, connection.id, repository.id


def _patch(board: Board, key: str, body: dict[str, object]) -> httpx.Response:
    response: httpx.Response = board.client.patch(f"/api/cards/{key}", json=body, headers=_WRITER)
    return response


def _locked(response: httpx.Response) -> bool:
    return (response.status_code, response.json()) == (409, {"detail": "target_locked"})


def test_rest_retarget_releases_attempt_when_pinned_repository_is_deleted(board: Board) -> None:
    store = board.store
    card, connection_id, first = _lost_create(board, "GONE")
    second = store.create_repository(connection_id, GitRepositoryCreate(project="acme/two"))
    assert _locked(_patch(board, "GONE", {"repository_id": second.id}))

    store.delete_repository(first)
    released = _patch(board, "GONE", {"repository_id": second.id})

    assert released.status_code == 200, released.text
    assert released.json()["repository_id"] == second.id
    assert released.json()["github_sync_error"] is None
    assert _create_attempt(store, card) == (None, None, None)


def test_rest_retarget_repins_attempt_for_the_same_project(board: Board) -> None:
    store = board.store
    card, connection_id, first = _lost_create(board, "REPIN")
    attempt, _target, started = _create_attempt(store, card)
    # A spare row first: SQLite hands a deleted row's id to the next insert.
    store.create_repository(connection_id, GitRepositoryCreate(project="acme/spare"))
    store.delete_repository(first)
    again = store.create_repository(connection_id, GitRepositoryCreate(project="Acme/One"))
    assert again.id != first

    moved = _patch(board, "REPIN", {"repository_id": again.id})

    assert moved.status_code == 200, moved.text
    assert moved.json()["repository_id"] == again.id
    kept, encoded, kept_started = _create_attempt(store, card)
    assert (kept, kept_started) == (attempt, started)
    pinned = IssueCreateTarget.model_validate_json(encoded or "")
    assert (pinned.repository_id, pinned.project) == (again.id, "Acme/One")

    # The next sync past the grace finds the first issue through the new row.
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        issue = {"number": 17, "state": "open", "body": f"<!-- cfactory-issue-create:{attempt} -->"}
        return httpx.Response(200, json=[issue])

    _age_create_attempt(store, card)
    recovered = github_sync.sync_card(store, card, transport=httpx.MockTransport(handler))
    assert recovered["ok"] and recovered["created"] is False
    assert "POST" not in methods
    settled = store.get("REPIN")
    assert settled is not None and settled.issue_ref == "Acme/One#17"
    assert _create_attempt(store, card) == (None, None, None)


def test_repin_refuses_a_description_change(board: Board) -> None:
    store = board.store
    card, connection_id, first = _lost_create(board, "REPIND")
    before = _create_attempt(store, card)
    store.create_repository(connection_id, GitRepositoryCreate(project="acme/spare"))
    store.delete_repository(first)
    again = store.create_repository(connection_id, GitRepositoryCreate(project="acme/one"))
    assert again.id != first

    refused = _patch(board, "REPIND", {"repository_id": again.id, "description": "edited"})

    assert refused.status_code == 409
    assert refused.json()["detail"]["reason"] == "description_conflict"
    unchanged = store.get("REPIND")
    assert unchanged is not None
    assert (unchanged.repository_id, unchanged.description) == (first, card.description)
    assert _create_attempt(store, card) == before
    assert _patch(board, "REPIND", {"repository_id": again.id}).status_code == 200


def test_rest_retarget_releases_attempt_when_pinned_connection_is_deleted(board: Board) -> None:
    store = board.store
    pinned_connection = store.create_connection(
        GitConnectionCreate(provider="github", base_url="https://pinned.test")
    )
    card = store.create(CardCreate(card_key="NOCONN", title="Lost"))
    lost = httpx.MockTransport(lambda _request: httpx.Response(504))
    assert not github_sync.sync_card(store, card, transport=lost)["ok"]
    encoded = _create_attempt(store, card)[1]
    pinned = IssueCreateTarget.model_validate_json(encoded or "")
    assert (pinned.repository_id, pinned.connection_id) == (None, pinned_connection.id)
    other = store.create_connection(GitConnectionCreate(provider="github"))
    destination = store.create_repository(other.id, GitRepositoryCreate(project="acme/two"))
    assert _locked(_patch(board, "NOCONN", {"repository_id": destination.id}))

    store.delete_connection(pinned_connection.id)
    released = _patch(board, "NOCONN", {"repository_id": destination.id})

    assert released.status_code == 200, released.text
    assert _create_attempt(store, card) == (None, None, None)


def _lost_mixed_create(
    board: Board, key: str, monkeypatch: pytest.MonkeyPatch
) -> tuple[Card, int, int, int]:
    """A lost issue create on a mixed connection; returns card, work, code and repository ids."""
    settings = Settings(
        github_token=_PROVIDER_TOKEN,
        github_repo="acme/widgets",
        credential_key=f"v1:{base64.b64encode(b'k7' * 16).decode()}",
    )
    monkeypatch.setattr(cards, "get_settings", lambda: settings)
    monkeypatch.setattr(github_sync, "get_settings", lambda: settings)
    store = board.store
    work = store.create_connection(
        GitConnectionCreate(provider="github", base_url="https://pinned.test")
    )
    store.set_connection_credential(work.id, "fake-work-key")
    code = store.create_connection(
        GitConnectionCreate(provider="github", work_item_connection_id=work.id)
    )
    repository = store.create_repository(
        code.id, GitRepositoryCreate(project="acme/code", work_item_project="acme/one")
    )
    card = store.create(CardCreate(card_key=key, title="Lost", repository_id=repository.id))
    lost = httpx.MockTransport(lambda _request: httpx.Response(504))
    assert not github_sync.sync_card(store, card, transport=lost)["ok"]
    pinned = IssueCreateTarget.model_validate_json(_create_attempt(store, card)[1] or "")
    assert (pinned.connection_id, pinned.repository_id) == (work.id, repository.id)
    return card, work.id, code.id, repository.id


def test_rest_retarget_releases_attempt_when_pinned_work_item_connection_is_deleted(
    board: Board, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = board.store
    card, work_id, code_id, first = _lost_mixed_create(board, "NOWORK", monkeypatch)
    before = _create_attempt(store, card)
    second = store.create_repository(
        code_id, GitRepositoryCreate(project="acme/two", work_item_project="acme/other")
    )

    # Detached but not deleted: it can be attached again, so the card stays locked.
    store.update_connection(code_id, GitConnectionUpdate(work_item_connection_id=None))
    assert _locked(_patch(board, "NOWORK", {"repository_id": second.id}))
    assert _create_attempt(store, card) == before

    store.delete_connection(work_id)
    assert _locked(_patch(board, "NOWORK", {"issue_ref": "acme/one#5"}))
    assert _create_attempt(store, card) == before
    unmoved = _patch(board, "NOWORK", {"repository_id": first})
    assert unmoved.status_code == 200, unmoved.text
    assert _create_attempt(store, card) == before

    response = board.client.post(
        "/mcp",
        headers=_WRITER,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "cfactory_update_card",
                "arguments": {"card_key": "NOWORK", "repository_id": second.id},
            },
        },
    )
    assert "target_locked" in response.text
    assert _create_attempt(store, card) == before

    _age_create_attempt(store, card)
    aged = _create_attempt(store, card)
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(200, json=[])

    synced = github_sync.sync_card(store, card, transport=httpx.MockTransport(handler))
    assert not synced["ok"]
    assert "POST" not in methods
    assert _create_attempt(store, card) == aged

    released = _patch(board, "NOWORK", {"repository_id": second.id})

    assert released.status_code == 200, released.text
    assert released.json()["repository_id"] == second.id
    assert _create_attempt(store, card) == (None, None, None)


def test_rest_retarget_repins_attempt_when_pinned_work_item_connection_is_recreated(
    board: Board, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = board.store
    card, work_id, code_id, _first = _lost_mixed_create(board, "REWORK", monkeypatch)
    attempt, _target, started = _create_attempt(store, card)
    store.update_connection(code_id, GitConnectionUpdate(work_item_connection_id=None))
    store.delete_connection(work_id)
    again = store.create_connection(
        GitConnectionCreate(provider="github", base_url="https://pinned.test")
    )
    assert again.id != work_id
    store.set_connection_credential(again.id, "fake-work-key")
    repository = store.create_repository(again.id, GitRepositoryCreate(project="Acme/One"))

    moved = _patch(board, "REWORK", {"repository_id": repository.id})

    assert moved.status_code == 200, moved.text
    assert moved.json()["repository_id"] == repository.id
    kept, encoded, kept_started = _create_attempt(store, card)
    assert (kept, kept_started) == (attempt, started)
    pinned = IssueCreateTarget.model_validate_json(encoded or "")
    assert (pinned.connection_id, pinned.project) == (again.id, "Acme/One")

    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        issue = {"number": 17, "state": "open", "body": f"<!-- cfactory-issue-create:{attempt} -->"}
        return httpx.Response(200, json=[issue])

    _age_create_attempt(store, card)
    recovered = github_sync.sync_card(store, card, transport=httpx.MockTransport(handler))
    assert recovered["ok"] and recovered["created"] is False
    assert "POST" not in methods
    settled = store.get("REWORK")
    assert settled is not None and settled.issue_ref == "Acme/One#17"
    assert _create_attempt(store, card) == (None, None, None)


def test_rest_retarget_with_issue_ref_releases_and_adopts(board: Board) -> None:
    store = board.store
    card, connection_id, first = _lost_create(board, "BOTH")
    second = store.create_repository(connection_id, GitRepositoryCreate(project="acme/two"))
    store.delete_repository(first)

    adopted = _patch(board, "BOTH", {"repository_id": second.id, "issue_ref": "acme/two#5"})

    assert adopted.status_code == 200, adopted.text
    assert (adopted.json()["repository_id"], adopted.json()["issue_ref"]) == (
        second.id,
        "acme/two#5",
    )
    assert _create_attempt(store, card) == (None, None, None)


@pytest.mark.parametrize(
    "body", [{"issue_ref": "acme/two#5"}, {"repository_id": None}], ids=["issue-ref", "null"]
)
def test_write_without_a_new_repository_stays_locked_when_pinned_repository_is_deleted(
    board: Board, body: dict[str, object]
) -> None:
    store = board.store
    card, connection_id, first = _lost_create(board, "STALE")
    store.create_repository(connection_id, GitRepositoryCreate(project="acme/two"))
    before = _create_attempt(store, card)
    store.delete_repository(first)

    assert _locked(_patch(board, "STALE", body))
    assert _create_attempt(store, card) == before


def test_release_refuses_when_the_destination_cannot_be_resolved(board: Board) -> None:
    store = board.store
    card, _connection_id, first = _lost_create(board, "NODEST")
    before = _create_attempt(store, card)
    store.delete_repository(first)

    assert _locked(_patch(board, "NODEST", {"repository_id": 9999}))
    assert _create_attempt(store, card) == before


def test_retarget_stays_locked_when_pinned_target_changed(board: Board) -> None:
    store = board.store
    card, connection_id, first = _lost_create(board, "CHANGED")
    second = store.create_repository(connection_id, GitRepositoryCreate(project="acme/two"))
    before = _create_attempt(store, card)
    store.update_repository(first, GitRepositoryUpdate(project="acme/renamed"))

    assert _locked(_patch(board, "CHANGED", {"repository_id": second.id}))
    assert _create_attempt(store, card) == before


def test_mcp_retarget_stays_locked_when_pinned_repository_is_deleted(board: Board) -> None:
    store = board.store
    card, connection_id, first = _lost_create(board, "MCPGONE")
    second = store.create_repository(connection_id, GitRepositoryCreate(project="acme/two"))
    before = _create_attempt(store, card)
    store.delete_repository(first)

    response = board.client.post(
        "/mcp",
        headers=_WRITER,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "cfactory_update_card",
                "arguments": {"card_key": "MCPGONE", "repository_id": second.id},
            },
        },
    )

    assert "target_locked" in response.text
    assert _create_attempt(store, card) == before


def test_attempt_survives_sync_when_sync_is_turned_off(board: Board) -> None:
    store = board.store
    card = store.create(CardCreate(card_key="OFF", title="Lost"))
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(504)

    transport = httpx.MockTransport(handler)
    assert not github_sync.sync_card(store, card, transport=transport)["ok"]
    _age_create_attempt(store, card)
    before = _create_attempt(store, card)
    off = Settings(github_repo="acme/widgets")

    for _ in range(3):
        result = github_sync.sync_card(store, card, settings=off, transport=transport)
        assert result["error"] == _POSSIBLE_DUPLICATE

    assert _create_attempt(store, card) == before
    assert methods == ["POST"]
