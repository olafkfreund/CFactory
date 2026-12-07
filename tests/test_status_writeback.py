"""Issue state changes require confirmation and leave a revisioned audit trail."""

from __future__ import annotations

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from typing import cast
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cfactory import cards, enterprise, github_sync, mcp
from cfactory.access import CardAccess, card_access_dep
from cfactory.api_deps import action_transport_dep, audit_dep, cards_store_dep
from cfactory.app import create_app
from cfactory.audit import AuditStore
from cfactory.auth import KeyStore, keystore_dep
from cfactory.cards import Card, CardCreate, CardStore, IssueState
from cfactory.config import Settings
from fastapi import FastAPI
from fastapi.testclient import TestClient

_ISSUE_REF = "acme/widgets#42"
_CARD = "/api/cards/WIDGET"
_ACTION = f"{_CARD}/actions/issue-state"
_PENDING = "/api/tenants/default/cards/issue-state-pending"
_WRITER = {"Authorization": "Bearer write-key"}
_READER = {"Authorization": "Bearer read-key"}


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
        github_token="fake-provider-key",  # noqa: S106 — fake provider credential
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
    assert board.client.post(_ACTION, headers=_READER).status_code == 403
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
