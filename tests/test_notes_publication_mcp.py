"""MCP settings, scope, tenant binding, and threadpool tests for notes publication."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from threading import Event
from typing import Any, ClassVar
from unittest.mock import Mock

import httpx
import pytest
from cfactory import auth, cards, config, mcp
from cfactory.app import create_app
from cfactory.audit import AuditStore
from cfactory.cards import CardStore
from cfactory.git_connections import GitConnectionCreate, GitRepositoryCreate
from cfactory.notes_publication import NotesPublicationService
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_git_providers import (
    _NOTES_DIGEST,
    _NOTES_MARKDOWN,
    _NOTES_REPO_ID,
    _NOTES_TOKEN,
    FakeNotesGitHub,
)

_NOTES_READER = "cfk_notesreader000001"
_NOTES_WRITER = "cfk_noteswriter000001"
_NOTES_FULL = "cfk_notesfull00000001"
_GENERIC_RW = "cfk_genericrw00000001"
_LEGACY_TOKEN = "legacy-secret"  # noqa: S105 — test credential
_TENANT = "CFACTORY_NOTES_PUBLICATION_TENANT"
_PUBLIC_ALLOWLIST = "CFACTORY_NOTES_PUBLICATION_PUBLIC_ALLOWLIST"
_PRIVATE_ALLOWLIST = "CFACTORY_NOTES_PUBLICATION_PRIVATE_ALLOWLIST"
_GITHUB_TOKEN_FILE = "CFACTORY_NOTES_PUBLICATION_GITHUB_TOKEN_FILE"  # noqa: S105 — setting name

_TOOLS = {
    "cfactory_notes_publication_destination",
    "cfactory_publish_notes_pr",
    "cfactory_notes_publication_status",
}

_SAMPLE_PUBLISH = {
    "operation_id": "11111111-1111-4111-8111-111111111111",
    "project_id": "proj-1",
    "repository_id": 1,
    "repository_url": "https://github.com/acme/widgets",
    "github_repository_id": 42,
    "visibility": "private",
    "path": "standups/2026-11-30.md",
    "content": "# Standup\n\nAll green.\n",
    "content_sha256": "a" * 64,
}


class FakeNotesPublicationService:
    """In-memory fake implementing the shared NotesPublicationService interface."""

    calls: ClassVar[
        list[
            tuple[str, dict[str, Any], str, dict[str, list[int]], dict[str, list[int]] | None, Any]
        ]
    ] = []
    next_error: Exception | None = None
    entered: Event | None = None
    release: Event | None = None

    def __init__(  # noqa: PLR0913 — matches the real service constructor.
        self,
        cards: CardStore,
        audit: Any,
        public_allowlist: dict[str, list[int]],
        transport: httpx.BaseTransport | None = None,
        *,
        private_allowlist: dict[str, list[int]] | None = None,
        github_token_file: Path | None = None,
    ) -> None:
        assert github_token_file is None
        self.cards = cards
        self.audit = audit
        self.public_allowlist = public_allowlist
        self.private_allowlist = private_allowlist
        self.transport = transport

    def _record(self, method: str, args: dict[str, Any]) -> None:
        self.__class__.calls.append(
            (
                method,
                dict(args),
                self.cards.tenant,
                dict(self.public_allowlist),
                self.private_allowlist,
                self.transport,
            )
        )
        if self.__class__.next_error is not None:
            raise self.__class__.next_error
        if self.__class__.entered is not None and self.__class__.release is not None:
            self.__class__.entered.set()
            self.__class__.release.wait(30)

    def destination(self, args: dict[str, Any]) -> dict[str, Any]:
        self._record("destination", args)
        return {
            "repository_id": args["repository_id"],
            "repository_url": "https://github.com/acme/widgets",
            "github_repository_id": 42,
            "visibility": "private",
            "public_allowed": False,
        }

    def publish(self, args: dict[str, Any]) -> dict[str, Any]:
        self._record("publish", args)
        return {
            "outcome": "succeeded",
            "github_repository_id": args["github_repository_id"],
            "operation_id": args["operation_id"],
            "repository_id": args["repository_id"],
            "path": args["path"],
            "content_sha256": args["content_sha256"],
            "pull_request_number": 7,
            "pull_request_url": "https://github.com/acme/widgets/pull/7",
        }

    def status(self, args: dict[str, Any]) -> dict[str, Any]:
        self._record("status", args)
        if args.get("operation_id") == _SAMPLE_PUBLISH["operation_id"]:
            return {
                "outcome": "succeeded",
                "github_repository_id": 42,
                "operation_id": args["operation_id"],
                "repository_id": 1,
                "path": "standups/2026-11-30.md",
                "content_sha256": _SAMPLE_PUBLISH["content_sha256"],
                "pull_request_number": 7,
                "pull_request_url": "https://github.com/acme/widgets/pull/7",
            }
        return {"outcome": "unconfirmed"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CFACTORY_NOTES_PUBLICATION_TENANT", "acme")
    monkeypatch.setenv("CFACTORY_NOTES_PUBLICATION_PUBLIC_ALLOWLIST", '{"proj-1": [42]}')
    monkeypatch.delenv(_PRIVATE_ALLOWLIST, raising=False)
    monkeypatch.delenv(_GITHUB_TOKEN_FILE, raising=False)
    monkeypatch.setenv("CFACTORY_MULTI_TENANT", "false")
    monkeypatch.delenv("CFACTORY_MCP_SECRET", raising=False)
    monkeypatch.delenv("CFACTORY_MCP_DEV_OPEN", raising=False)
    config.reset_settings()
    auth.set_keys(
        {
            _NOTES_READER: {"notes_read"},
            _NOTES_WRITER: {"notes_write"},
            _NOTES_FULL: {"notes_read", "notes_write"},
            _GENERIC_RW: {"read", "write"},
        }
    )
    store = CardStore(f"sqlite:///{tmp_path / 'cards.db'}")
    audit = AuditStore(f"sqlite:///{tmp_path / 'audit.db'}", hmac_secret="mcp-notes-test")  # noqa: S106
    transport = httpx.MockTransport(lambda _req: httpx.Response(200, json={}))
    FakeNotesPublicationService.calls = []
    FakeNotesPublicationService.next_error = None
    FakeNotesPublicationService.entered = None
    FakeNotesPublicationService.release = None
    monkeypatch.setattr(mcp, "get_cards_store", lambda: store)
    monkeypatch.setattr(mcp, "cards_store_dep", lambda _tenant=None: store)
    monkeypatch.setattr(mcp, "get_audit_store", lambda: audit)
    monkeypatch.setattr(mcp, "action_transport_dep", lambda: transport)
    monkeypatch.setattr(mcp, "NotesPublicationService", FakeNotesPublicationService)
    app = create_app()
    yield app, store, transport
    auth.reset_keystore()
    config.reset_settings()


def _call(client, name, args=None, *, token=_NOTES_FULL, headers=None):
    req_headers = dict(headers or {})
    if token is not None:
        req_headers["Authorization"] = f"Bearer {token}"
    response = client.post(
        "/mcp",
        headers=req_headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": {} if args is None else args},
        },
    )
    payload = (
        json.loads(response.json()["result"]["content"][0]["text"])
        if response.status_code == 200 and "result" in response.json()
        else None
    )
    return response, payload


def _list_tools(client, *, token=_NOTES_FULL):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    response = client.post(
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert response.status_code == 200
    return {tool["name"]: tool for tool in response.json()["result"]["tools"]}


def test_settings_allowlist_and_tenant_validation(monkeypatch):
    monkeypatch.delenv("CFACTORY_NOTES_PUBLICATION_TENANT", raising=False)
    monkeypatch.delenv("CFACTORY_NOTES_PUBLICATION_PUBLIC_ALLOWLIST", raising=False)
    s = config.Settings()
    assert s.notes_publication_tenant is None
    assert s.notes_publication_public_allowlist == {}
    assert s.notes_publication_github_token_file is None

    monkeypatch.setenv("CFACTORY_NOTES_PUBLICATION_TENANT", "  ")
    monkeypatch.setenv("CFACTORY_NOTES_PUBLICATION_PUBLIC_ALLOWLIST", "")
    s = config.Settings()
    assert s.notes_publication_tenant is None
    assert s.notes_publication_public_allowlist == {}

    monkeypatch.setenv("CFACTORY_NOTES_PUBLICATION_TENANT", " acme ")
    monkeypatch.setenv("CFACTORY_NOTES_PUBLICATION_PUBLIC_ALLOWLIST", '{"proj-1": [12, 34]}')
    s = config.Settings()
    assert s.notes_publication_tenant == "acme"
    assert s.notes_publication_public_allowlist == {"proj-1": [12, 34]}


@pytest.mark.parametrize(
    "setting", ["CFACTORY_NOTES_PUBLICATION_PUBLIC_ALLOWLIST", _PRIVATE_ALLOWLIST]
)
def test_allowlists_reject_invalid_maps(monkeypatch, setting):
    for bad in [
        "not-json",
        "null",
        "[]",
        '{"": [1]}',
        '{"proj-1": 1}',
        '{"proj-1": [0]}',
        '{"proj-1": [-5]}',
        '{"proj-1": [true]}',
        '{"proj-1": ["1"]}',
    ]:
        monkeypatch.setenv(setting, bad)
        with pytest.raises(ValidationError, match=setting.removeprefix("CFACTORY_").lower()):
            config.Settings()


@pytest.mark.parametrize("blank", ["", "  "])
def test_private_allowlist_rejects_blank(monkeypatch, blank):
    monkeypatch.setenv(_PRIVATE_ALLOWLIST, blank)
    with pytest.raises(ValidationError, match="notes_publication_private_allowlist"):
        config.Settings()


@pytest.mark.parametrize(
    ("setting", "invalid"),
    [
        (_GITHUB_TOKEN_FILE, ""),
        (_GITHUB_TOKEN_FILE, "  "),
        (_GITHUB_TOKEN_FILE, "relative/github-token"),
        (_TENANT, None),
        (_TENANT, " "),
        (_PUBLIC_ALLOWLIST, '{"proj-1": [42]}'),
        (_PRIVATE_ALLOWLIST, None),
        (_PRIVATE_ALLOWLIST, "{}"),
        (_PRIVATE_ALLOWLIST, '{"proj-1": []}'),
        (_PRIVATE_ALLOWLIST, '{"proj-1": [0]}'),
        (_PRIVATE_ALLOWLIST, '{"proj-1": [9223372036854775808]}'),
        (_PRIVATE_ALLOWLIST, '{"proj-1": [42, 43]}'),
        (_PRIVATE_ALLOWLIST, '{"proj-1": [42], "proj-2": [43]}'),
    ],
)
def test_mounted_github_token_file_requires_valid_path_and_policy(monkeypatch, setting, invalid):
    monkeypatch.setenv(_GITHUB_TOKEN_FILE, "/fixture/github-token")
    monkeypatch.setenv(_TENANT, "acme")
    monkeypatch.setenv(_PUBLIC_ALLOWLIST, "{}")
    monkeypatch.setenv(_PRIVATE_ALLOWLIST, '{"proj-1": [42]}')
    if invalid is None:
        monkeypatch.delenv(setting)
    else:
        monkeypatch.setenv(setting, invalid)
    with pytest.raises(ValidationError, match="notes_publication_github_token_file"):
        config.Settings(_env_file=None)


def test_unset_tenant_hides_and_disables_tools(env, monkeypatch):
    monkeypatch.delenv("CFACTORY_NOTES_PUBLICATION_TENANT", raising=False)
    config.reset_settings()
    client = TestClient(env[0])

    tools = _list_tools(client)
    assert _TOOLS.isdisjoint(tools)

    for name in _TOOLS:
        resp, payload = _call(client, name, {})
        assert resp.status_code == 200
        assert payload == {"error": f"unknown tool: {name}"}


def test_tool_catalog_and_schemas(env):
    client = TestClient(env[0])
    tools = _list_tools(client)
    assert set(tools) >= _TOOLS
    assert set(tools["cfactory_notes_publication_destination"]["inputSchema"]["required"]) == {
        "project_id",
        "repository_id",
    }
    assert set(tools["cfactory_publish_notes_pr"]["inputSchema"]["required"]) == {
        "operation_id",
        "project_id",
        "repository_id",
        "repository_url",
        "github_repository_id",
        "visibility",
        "path",
        "content",
        "content_sha256",
    }
    assert set(tools["cfactory_notes_publication_status"]["inputSchema"]["required"]) == {
        "operation_id"
    }


def test_scope_enforcement_and_existing_tools_unchanged(env, monkeypatch):
    client = TestClient(env[0])

    # notes_read allows destination/status, denies publish and ordinary tools
    resp, _ = _call(
        client,
        "cfactory_notes_publication_destination",
        {"project_id": "proj-1", "repository_id": 1},
        token=_NOTES_READER,
    )
    assert resp.status_code == 200
    resp, _ = _call(
        client,
        "cfactory_notes_publication_status",
        {"operation_id": _SAMPLE_PUBLISH["operation_id"]},
        token=_NOTES_READER,
    )
    assert resp.status_code == 200
    resp, _ = _call(client, "cfactory_publish_notes_pr", _SAMPLE_PUBLISH, token=_NOTES_READER)
    assert resp.status_code == 403
    resp, _ = _call(client, "cfactory_list_cards", {}, token=_NOTES_READER)
    assert resp.status_code == 403

    # notes_write allows publish, denies destination/status
    resp, _ = _call(client, "cfactory_publish_notes_pr", _SAMPLE_PUBLISH, token=_NOTES_WRITER)
    assert resp.status_code == 200
    resp, _ = _call(
        client,
        "cfactory_notes_publication_status",
        {"operation_id": _SAMPLE_PUBLISH["operation_id"]},
        token=_NOTES_WRITER,
    )
    assert resp.status_code == 403

    # Generic read,write key is denied on all notes publication tools, still works for existing
    for name, args in [
        ("cfactory_notes_publication_destination", {"project_id": "proj-1", "repository_id": 1}),
        ("cfactory_publish_notes_pr", _SAMPLE_PUBLISH),
        ("cfactory_notes_publication_status", {"operation_id": _SAMPLE_PUBLISH["operation_id"]}),
    ]:
        resp, _ = _call(client, name, args, token=_GENERIC_RW)
        assert resp.status_code == 403
    resp, _ = _call(client, "cfactory_list_cards", {}, token=_GENERIC_RW)
    assert resp.status_code == 200

    # Legacy MCP secret does not confer notes scopes
    monkeypatch.setenv("CFACTORY_MCP_SECRET", _LEGACY_TOKEN)
    config.reset_settings()
    for name in _TOOLS:
        resp, _ = _call(client, name, {}, token=_LEGACY_TOKEN)
        assert resp.status_code == 403

    # Dev-open does not confer notes scopes
    auth.reset_keystore()
    monkeypatch.delenv("CFACTORY_MCP_SECRET", raising=False)
    monkeypatch.setenv("CFACTORY_MCP_DEV_OPEN", "true")
    config.reset_settings()
    for name in _TOOLS:
        resp, _ = _call(client, name, {}, token=None)
        assert resp.status_code == 403


def test_explicit_tenant_scoping_and_spoofed_header_rejection(env, monkeypatch):
    client = TestClient(env[0])

    # Explicitly scoped to configured tenant even with MULTI_TENANT=false
    resp, payload = _call(
        client,
        "cfactory_notes_publication_destination",
        {"project_id": "proj-1", "repository_id": 1},
    )
    assert resp.status_code == 200
    assert payload["github_repository_id"] == 42
    method, _, tenant, public_allowlist, private_allowlist, transport = (
        FakeNotesPublicationService.calls[-1]
    )
    assert method == "destination"
    assert tenant == "acme"
    assert public_allowlist == {"proj-1": [42]}
    assert private_allowlist is None
    assert transport is env[2]

    # Matching X-Tenant-Id header is accepted
    resp, _ = _call(
        client,
        "cfactory_notes_publication_status",
        {"operation_id": _SAMPLE_PUBLISH["operation_id"]},
        headers={"X-Tenant-Id": "acme"},
    )
    assert resp.status_code == 200

    # Conflicting X-Tenant-Id header is rejected before resolution without echoing inputs
    for multi_tenant in ("false", "true"):
        monkeypatch.setenv("CFACTORY_MULTI_TENANT", multi_tenant)
        config.reset_settings()
        calls_before = len(FakeNotesPublicationService.calls)
        resp, _ = _call(
            client,
            "cfactory_publish_notes_pr",
            _SAMPLE_PUBLISH,
            headers={"X-Tenant-Id": "spoofed-tenant-xyz"},
        )
        assert resp.status_code == 403
        assert "spoofed-tenant-xyz" not in resp.text
        assert "acme" not in resp.text
        assert len(FakeNotesPublicationService.calls) == calls_before


def test_malformed_arguments_and_transport_exceptions_do_not_echo(env, caplog):
    client = TestClient(env[0])

    resp, payload = _call(client, "cfactory_publish_notes_pr", ["secret-note-body"])
    assert resp.status_code == 200
    assert payload == {"outcome": "refused", "error": "invalid arguments"}
    assert "secret-note-body" not in resp.text

    _, status = _call(client, "cfactory_notes_publication_status", ["secret-note-body"])
    assert status == {"outcome": "unconfirmed"}
    _, destination = _call(client, "cfactory_notes_publication_destination", ["secret-note-body"])
    assert destination == {"error": "invalid arguments"}

    FakeNotesPublicationService.next_error = httpx.ConnectError("secret-upstream-token")
    resp, payload = _call(client, "cfactory_publish_notes_pr", _SAMPLE_PUBLISH)
    assert resp.status_code == 200
    assert payload == {"outcome": "unconfirmed"}
    assert "secret-upstream-token" not in resp.text
    assert "All green." not in resp.text
    assert "secret-upstream-token" not in caplog.text


def test_publish_and_status_envelopes_and_indistinguishable_unconfirmed(env):
    client = TestClient(env[0])

    resp, pub_payload = _call(client, "cfactory_publish_notes_pr", _SAMPLE_PUBLISH)
    assert resp.status_code == 200
    assert pub_payload["outcome"] == "succeeded"
    assert pub_payload["pull_request_number"] == 7

    resp, known_status = _call(
        client,
        "cfactory_notes_publication_status",
        {"operation_id": _SAMPLE_PUBLISH["operation_id"]},
    )
    assert resp.status_code == 200
    assert known_status["outcome"] == "succeeded"

    _, unknown_status = _call(
        client,
        "cfactory_notes_publication_status",
        {"operation_id": "22222222-2222-4222-8222-222222222222"},
    )
    _, foreign_status = _call(
        client,
        "cfactory_notes_publication_status",
        {"operation_id": "33333333-3333-4333-8333-333333333333"},
    )
    assert unknown_status == {"outcome": "unconfirmed"}
    assert foreign_status == unknown_status


def test_publication_mcp_calls_the_real_service_without_disclosing_notes(env, monkeypatch):
    monkeypatch.setattr(mcp, "NotesPublicationService", NotesPublicationService)
    client = TestClient(env[0])
    operation_id = _SAMPLE_PUBLISH["operation_id"]
    # The actual CFactory service refuses a hash mismatch and has no operation to reconcile.
    _, rejected = _call(client, "cfactory_publish_notes_pr", _SAMPLE_PUBLISH)
    assert rejected == {"outcome": "refused", "operation_id": operation_id}
    _, unresolved = _call(
        client, "cfactory_notes_publication_status", {"operation_id": operation_id}
    )
    assert unresolved == {"outcome": "unconfirmed"}


@pytest.mark.parametrize("private_allowlist", [None, {}, {"proj-1": [_NOTES_REPO_ID]}])
def test_private_allowlist_through_real_mcp(env, monkeypatch, private_allowlist):
    app, store, _ = env
    if private_allowlist is not None:
        monkeypatch.setenv(_PRIVATE_ALLOWLIST, json.dumps(private_allowlist))
    monkeypatch.setenv("CFACTORY_NOTES_PUBLICATION_PUBLIC_ALLOWLIST", "{}")
    config.reset_settings()
    assert config.get_settings().notes_publication_private_allowlist == private_allowlist
    key = "v1:" + base64.b64encode(b"k1" * 16).decode()
    monkeypatch.setattr(cards, "get_settings", lambda: config.Settings(credential_key=key))
    monkeypatch.setattr(mcp, "NotesPublicationService", NotesPublicationService)
    gh = FakeNotesGitHub()
    monkeypatch.setattr(mcp, "action_transport_dep", lambda: httpx.MockTransport(gh.handler))
    scoped = store.scoped("acme")
    conn = scoped.create_connection(GitConnectionCreate(provider="github"))
    repo = scoped.create_repository(
        conn.id,
        GitRepositoryCreate(project=gh.metadata["full_name"], aifactory_project_id="proj-1"),
    )
    scoped.set_connection_credential(conn.id, _NOTES_TOKEN)

    client = TestClient(app)
    destination = {"project_id": "proj-1", "repository_id": repo.id}
    args = {
        **_SAMPLE_PUBLISH,
        **destination,
        "github_repository_id": _NOTES_REPO_ID,
        "content": _NOTES_MARKDOWN,
        "content_sha256": _NOTES_DIGEST,
    }
    operation = {"operation_id": args["operation_id"]}
    _, preview = _call(client, "cfactory_notes_publication_destination", destination)
    _, published = _call(client, "cfactory_publish_notes_pr", args)
    if private_allowlist == {}:
        assert preview == {"error": "notes publication unavailable"}
        assert published == {"outcome": "refused", **operation}
        assert [request.method for request in gh.requests] == ["GET", "GET"]
        return

    assert preview == {
        name: args[name]
        for name in ("repository_id", "repository_url", "github_repository_id", "visibility")
    } | {"public_allowed": False}
    assert published["outcome"] == "succeeded"
    assert gh.content == _NOTES_MARKDOWN.encode()
    read_start = len(gh.requests)
    assert _call(client, "cfactory_notes_publication_status", operation)[1] == published
    assert _call(client, "cfactory_publish_notes_pr", args)[1] == published

    monkeypatch.setenv(_PRIVATE_ALLOWLIST, "{}")
    config.reset_settings()
    unresolved = {"outcome": "unconfirmed"}
    assert _call(client, "cfactory_notes_publication_status", operation)[1] == unresolved
    assert _call(client, "cfactory_publish_notes_pr", args)[1] == unresolved
    assert all(request.method == "GET" for request in gh.requests[read_start:])
    assert gh.mutations == ["branch", "file", "pr"]


@pytest.fixture
def mounted_mcp(env, tmp_path, monkeypatch):
    app, store, _ = env
    token_file = tmp_path / "github-token"
    monkeypatch.setenv(_GITHUB_TOKEN_FILE, str(token_file))
    monkeypatch.setenv(_PUBLIC_ALLOWLIST, "{}")
    monkeypatch.setenv(_PRIVATE_ALLOWLIST, json.dumps({"proj-1": [_NOTES_REPO_ID]}))
    config.reset_settings()
    assert config.get_settings().notes_publication_github_token_file == token_file
    shared_credential = Mock(side_effect=AssertionError)
    monkeypatch.setattr(CardStore, "connection_credential", shared_credential)
    monkeypatch.setattr(mcp, "NotesPublicationService", NotesPublicationService)
    yield app, store, token_file
    shared_credential.assert_not_called()


def test_mounted_mcp_rejects_wrong_tenant_before_reading_token(mounted_mcp, monkeypatch):
    read_token = Mock(side_effect=AssertionError)
    monkeypatch.setattr(Path, "read_bytes", read_token)
    response, _ = _call(
        TestClient(mounted_mcp[0]),
        "cfactory_publish_notes_pr",
        _SAMPLE_PUBLISH,
        headers={"X-Tenant-Id": "other-tenant"},
    )
    assert response.status_code == 403
    read_token.assert_not_called()


@pytest.mark.parametrize("lose_token", [False, True])
def test_mounted_github_token_through_real_mcp(mounted_mcp, monkeypatch, caplog, lose_token):
    app, store, token_file = mounted_mcp
    gh = FakeNotesGitHub()
    token = "fixture-mounted-token"  # noqa: S105 — fixture credential
    caplog.set_level("DEBUG")

    def github(request):
        assert (request.url.scheme, request.url.host, request.url.port) == (
            "https",
            "api.github.com",
            None,
        )
        assert request.headers["Authorization"] == f"Bearer {token}"
        request.headers["Authorization"] = f"Bearer {_NOTES_TOKEN}"
        return gh.handler(request)

    monkeypatch.setattr(mcp, "action_transport_dep", lambda: httpx.MockTransport(github))
    scoped = store.scoped("acme")
    conn = scoped.create_connection(GitConnectionCreate(provider="github"))
    repo = scoped.create_repository(
        conn.id,
        GitRepositoryCreate(project=gh.metadata["full_name"], aifactory_project_id="proj-1"),
    )
    client = TestClient(app)
    destination = {"project_id": "proj-1", "repository_id": repo.id}
    args = {
        **_SAMPLE_PUBLISH,
        **destination,
        "github_repository_id": _NOTES_REPO_ID,
        "content": _NOTES_MARKDOWN,
        "content_sha256": _NOTES_DIGEST,
    }
    operation = {"operation_id": args["operation_id"]}
    token_file.write_bytes(f"{token}\r\n".encode())
    _, preview = _call(client, "cfactory_notes_publication_destination", destination)
    assert preview["github_repository_id"] == _NOTES_REPO_ID

    def rotate_after_branch(mutation):
        nonlocal token
        if mutation == "branch":
            if lose_token:
                token_file.unlink()
                return
            token = "fixture-refreshed-token"  # noqa: S105 — fixture credential
            refreshed = token_file.with_name("github-token-next")
            refreshed.write_text(token, encoding="utf-8")
            refreshed.replace(token_file)

    gh.after_mutation = rotate_after_branch
    response, published = _call(client, "cfactory_publish_notes_pr", args)
    if lose_token:
        assert published["outcome"] == "unconfirmed"
        assert gh.mutations == ["branch"]
        assert token not in response.text and token not in caplog.text
        return
    assert published["outcome"] == "succeeded"
    read_start = len(gh.requests)
    assert _call(client, "cfactory_notes_publication_status", operation)[1] == published
    assert _call(client, "cfactory_publish_notes_pr", args)[1] == published

    token_file.write_text(f"{token}\nextra-line\n", encoding="utf-8")
    unresolved = {"outcome": "unconfirmed"}
    for tool, request in [
        ("cfactory_notes_publication_status", operation),
        ("cfactory_publish_notes_pr", args),
    ]:
        response, payload = _call(client, tool, request)
        assert payload == unresolved
        assert token not in response.text
    assert token not in caplog.text
    assert all(request.method == "GET" for request in gh.requests[read_start:])
    assert gh.mutations == ["branch", "file", "pr"]


def test_notes_publication_runs_in_threadpool(env):
    async def exercise():
        entered = Event()
        release = Event()
        FakeNotesPublicationService.entered = entered
        FakeNotesPublicationService.release = release
        transport = httpx.ASGITransport(app=env[0])
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:

            async def call(method: str, params: dict[str, Any]):
                return await client.post(
                    "/mcp",
                    headers={"Authorization": f"Bearer {_NOTES_FULL}"},
                    json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                )

            slow = asyncio.create_task(
                call(
                    "tools/call",
                    {"name": "cfactory_publish_notes_pr", "arguments": _SAMPLE_PUBLISH},
                )
            )
            await asyncio.to_thread(entered.wait, 20)
            assert entered.is_set()
            try:
                listed = await asyncio.wait_for(call("tools/list", {}), timeout=20)
                assert listed.status_code == 200
                assert not slow.done()  # answered while the slow call was still running
            finally:
                release.set()
            finished = await asyncio.wait_for(slow, timeout=20)
            assert finished.status_code == 200

    asyncio.run(exercise())
