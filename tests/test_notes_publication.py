"""The real publication service against fake GitHub and a temporary ledger."""

from __future__ import annotations

import base64
import json
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from cfactory import cards as cards_module, git_install
from cfactory.audit import AuditStore
from cfactory.card_ops import AuditContext
from cfactory.cards import CardStore
from cfactory.config import Settings
from cfactory.git_connections import GitConnectionCreate, GitRepositoryCreate, GitRepositoryUpdate
from cfactory.notes_publication import NotesPublicationService
from cfactory.notes_publication_store import NotesPublicationStore
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import event
from test_git_providers import (
    _NOTES_DIGEST,
    _NOTES_MARKDOWN,
    _NOTES_PATH,
    _NOTES_PR,
    _NOTES_REPO_ID,
    _NOTES_TOKEN,
    FakeNotesGitHub,
)

_PROJECT = "project-601"
_TENANT = "notes"
_AUDIT_KEY = "notes-test-audit"
_V1 = "v1:" + base64.b64encode(b"k1" * 16).decode()
_V2 = "v2:" + base64.b64encode(b"k2" * 16).decode()


@pytest.fixture
def publication(tmp_path, monkeypatch):
    settings = Settings(credential_key=_V1, github_token="ambient-fake-credential")  # noqa: S106
    monkeypatch.setattr(cards_module, "get_settings", lambda: settings)
    url = f"sqlite:///{tmp_path / 'notes.db'}"
    store = CardStore(url).scoped(_TENANT)
    connection = store.create_connection(GitConnectionCreate(provider="github"))
    repo = store.create_repository(
        connection.id, GitRepositoryCreate(project="acme/widgets", aifactory_project_id=_PROJECT)
    )
    store.set_connection_credential(connection.id, _NOTES_TOKEN)
    audit = AuditContext(AuditStore(url, hmac_secret=_AUDIT_KEY), "notes-service")

    gh = FakeNotesGitHub()
    transport = httpx.MockTransport(gh.handler)
    service = NotesPublicationService(store, audit, {}, transport)
    args = {
        "operation_id": str(uuid4()),
        "project_id": _PROJECT,
        "repository_id": repo.id,
        "repository_url": gh.metadata["html_url"],
        "github_repository_id": _NOTES_REPO_ID,
        "visibility": "private",
        "path": _NOTES_PATH,
        "content": _NOTES_MARKDOWN,
        "content_sha256": _NOTES_DIGEST,
    }
    return url, store, audit, gh, service, args, connection.id


def _only_id(args):
    return {"operation_id": args["operation_id"]}


def _destination_args(args):
    return {key: args[key] for key in ("project_id", "repository_id")}


def _saved(store, args):
    row = store.notes_publications().get(args["operation_id"])
    if row is None:
        return None
    return {column.name: getattr(row, column.name) for column in row.__table__.columns}


@pytest.fixture
def mounted_publication(publication, tmp_path, monkeypatch):
    _, store, audit, gh, _, _, _ = publication
    token_file = tmp_path / "github-token"
    token_file.write_text(f"{_NOTES_TOKEN}\n", encoding="utf-8")
    shared_credential = Mock(wraps=store.connection_credential)
    monkeypatch.setattr(store, "connection_credential", shared_credential)
    service = NotesPublicationService(
        store,
        audit,
        {},
        httpx.MockTransport(gh.handler),
        private_allowlist={_PROJECT: [_NOTES_REPO_ID]},
        github_token_file=token_file,
    )
    yield service, token_file
    shared_credential.assert_not_called()


@pytest.mark.parametrize(
    "contents",
    [None, b"", b"\n", b"fixture\n\n", b"fixture\r", b"fixture token\n", b"fixture\x00", b"\xff"],
)
def test_mounted_file_refuses_missing_or_malformed_token(
    publication, mounted_publication, contents
):
    _, store, _, gh, _, args, _ = publication
    service, token_file = mounted_publication
    if contents is None:
        token_file.unlink()
    else:
        token_file.write_bytes(contents)
    assert service.destination(_destination_args(args)) == {
        "error": "notes publication unavailable"
    }
    assert service.publish(args) == {"outcome": "refused", **_only_id(args)}
    assert not gh.requests and _saved(store, args) is None


def test_mounted_file_refuses_unreadable_token(publication, mounted_publication, monkeypatch):
    _, store, _, gh, _, args, _ = publication
    service, _ = mounted_publication
    monkeypatch.setattr(Path, "read_bytes", Mock(side_effect=PermissionError(_NOTES_TOKEN)))
    assert service.destination(_destination_args(args)) == {
        "error": "notes publication unavailable"
    }
    assert service.publish(args) == {"outcome": "refused", **_only_id(args)}
    assert not gh.requests and _saved(store, args) is None


def test_mounted_file_checks_project_membership_and_origin_before_reading(
    publication, mounted_publication, monkeypatch
):
    _, store, _, gh, _, args, conn = publication
    service, _ = mounted_publication
    read = Mock(side_effect=AssertionError)
    monkeypatch.setattr(Path, "read_bytes", read)
    different_project = "other-project"
    other = store.create_repository(
        conn, GitRepositoryCreate(project="acme/other", aifactory_project_id=different_project)
    )
    remote = store.create_connection(
        GitConnectionCreate(provider="github", base_url="https://api.github.test")
    )
    other_host = store.create_repository(
        remote.id, GitRepositoryCreate(project="acme/widgets", aifactory_project_id=_PROJECT)
    )
    for project, repository in [
        (_PROJECT.upper(), args["repository_id"]),
        (_PROJECT, other.id),
        (different_project, other.id),
        (_PROJECT, other_host.id),
    ]:
        request = {**args, "project_id": project, "repository_id": repository}
        assert service.destination(_destination_args(request)) == {
            "error": "notes publication unavailable"
        }
        assert service.publish(request) == {"outcome": "refused", **_only_id(args)}
    read.assert_not_called()
    assert not gh.requests and _saved(store, args) is None


@pytest.mark.parametrize("status_code", [401, 307])
def test_mounted_token_provider_rejection_has_no_fallback_or_leak(
    publication, mounted_publication, status_code, caplog
):
    _, store, _, gh, _, args, _ = publication
    service, _ = mounted_publication
    gh.overrides[""] = lambda _: httpx.Response(
        status_code, headers={"Location": "https://elsewhere.invalid"}, text=_NOTES_TOKEN
    )
    assert service.destination(_destination_args(args)) == {
        "error": "notes publication unavailable"
    }
    assert service.publish(args) == {"outcome": "unconfirmed", **_only_id(args)}
    assert [request.method for request in gh.requests] == ["GET", "GET"]
    assert _saved(store, args) is None and _NOTES_TOKEN not in caplog.text


def test_destination_publish_replay_and_status_use_the_same_binding(publication):
    url, store, audit, gh, service, args, _ = publication
    assert service.destination(_destination_args(args)) == {
        key: args[key]
        for key in ("repository_id", "repository_url", "github_repository_id", "visibility")
    } | {"public_allowed": False}
    result = {
        "outcome": "succeeded",
        "github_repository_id": _NOTES_REPO_ID,
        **_only_id(args),
        "repository_id": args["repository_id"],
        "path": _NOTES_PATH,
        "content_sha256": _NOTES_DIGEST,
        "pull_request_number": _NOTES_PR,
        "pull_request_url": f"{args['repository_url']}/pull/{_NOTES_PR}",
    }
    assert service.publish(args) == result
    assert gh.content == _NOTES_MARKDOWN.encode()
    saved = _saved(store, args)
    assert saved["phase"] == "succeeded" and saved["claimed_path"] == _NOTES_PATH
    restarted = NotesPublicationService(
        CardStore(url, create=False).scoped(_TENANT), audit, {}, httpx.MockTransport(gh.handler)
    )
    for outcome in (restarted.publish(args), restarted.status(_only_id(args))):
        assert outcome == result
    assert _saved(store, args) == saved
    assert gh.mutations == ["branch", "file", "pr"]
    events = audit.audit.list()
    publication_events = [
        event.kind for event in events if event.kind.startswith("notes_publication_")
    ]
    assert publication_events == [
        "notes_publication_succeeded",
        "notes_publication_pr_authorized",
        "notes_publication_file_authorized",
        "notes_publication_branch_authorized",
    ]
    serialized = json.dumps([saved, result, [item.model_dump(mode="json") for item in events]])
    assert _NOTES_MARKDOWN not in serialized and "Un café" not in serialized
    assert _NOTES_TOKEN not in serialized


@pytest.mark.parametrize("new_tip_has_notes", [False, True])
def test_advanced_default_branch_is_checked_for_conflicts(publication, new_tip_has_notes):
    _, store, _, gh, service, args, _ = publication
    tip = "9" * 40
    tree = "8" * 40

    def advance_base(phase):
        if phase == "file":
            gh.overrides["/commits/main"] = lambda _: httpx.Response(200, json={"sha": tip})
            gh.overrides[f"/commits/{tip}"] = lambda _: httpx.Response(
                200, json={"sha": tip, "commit": {"tree": {"sha": tree}}}
            )
            entries = (
                [{"path": "standups", "mode": "040000", "type": "tree", "sha": "e" * 40}]
                if new_tip_has_notes
                else []
            )
            gh.overrides[f"/git/trees/{tree}"] = lambda _: gh.tree(tree, entries)
        elif phase == "pr":
            gh.pr["base"]["sha"] = tip

    gh.after_mutation = advance_base
    result = service.publish(args)
    assert any(request.url.path.endswith(f"/commits/{tip}") for request in gh.requests)
    if new_tip_has_notes:
        assert result["outcome"] == "unconfirmed"
        assert gh.mutations == ["branch", "file"]
        assert _saved(store, args)["claimed_path"] == args["path"]
    else:
        assert result["outcome"] == "succeeded"
        assert gh.mutations == ["branch", "file", "pr"]


def test_verified_status_reads_the_recorded_pull_request(publication):
    _, _, _, gh, service, args, _ = publication
    result = service.publish(args)
    assert result["outcome"] == "succeeded"
    gh.overrides["/pulls"] = lambda _: httpx.Response(503)
    assert service.status(_only_id(args)) == result


@pytest.mark.parametrize(
    "changes",
    [
        {"path": "standups/2026-02-29.md"},
        {"path": "standups/2026-11-31.md"},
        {"path": "Standups/2026-11-30.md"},
        {"path": "standups/\uff12\uff10\uff12\uff16-11-30.md"},
        {"path": "standups/0000-01-01.md"},
        {"path": "standups/../2026-11-30.md"},
        {"path": "standups/2026-11-30.md\n"},
        {"content_sha256": "0" * 64},
        {"content": "\ud800"},
        {"repository_id": True},
        {"github_repository_id": True},
        {"repository_url": "https://github.com.evil.test/acme/widgets"},
        {"operation_id": "not-an-operation"},
        {"operation_id": "0" * 36},
        {"extra": "not allowed"},
    ],
)
def test_invalid_inputs_have_no_ledger_credential_or_provider_effect(publication, changes):
    _, store, audit, gh, service, args, _ = publication
    result = service.publish({**args, **changes})
    assert result["outcome"] == "refused"
    assert not gh.requests and not audit.audit.list()
    assert _saved(store, args) is None


def test_byte_limit_checks_exact_utf8_and_accepts_64_kibibytes(publication):
    _, _, _, gh, service, args, _ = publication
    valid = "é" * (32 * 1024)
    too_big = valid + "é"
    assert (
        service.publish(
            {**args, "content": too_big, "content_sha256": sha256(too_big.encode()).hexdigest()}
        )["outcome"]
        == "refused"
    )
    assert not gh.requests
    good = {**args, "content": valid, "content_sha256": sha256(valid.encode()).hexdigest()}
    assert service.publish(good)["outcome"] == "succeeded"
    assert gh.content == valid.encode()


def test_public_requires_explicit_project_and_repository_allowlist(publication):
    _, store, audit, gh, _, args, _ = publication
    transport = httpx.MockTransport(gh.handler)
    service = NotesPublicationService(
        store, audit, {}, transport, private_allowlist={_PROJECT: [_NOTES_REPO_ID]}
    )
    gh.metadata.update(visibility="public", private=False)
    args["visibility"] = "public"
    assert service.destination(_destination_args(args)) == {
        "error": "notes publication unavailable"
    }
    assert service.publish(args)["outcome"] == "refused"
    assert not gh.mutations and _saved(store, args) is None
    allowed = NotesPublicationService(
        store, audit, {_PROJECT: [_NOTES_REPO_ID]}, transport, private_allowlist={}
    )
    assert allowed.destination(_destination_args(args))["public_allowed"] is True
    assert allowed.publish(args)["outcome"] == "succeeded"


@pytest.mark.parametrize(
    "project,github_id", [(_PROJECT, _NOTES_REPO_ID + 1), ("other-project", _NOTES_REPO_ID)]
)
@pytest.mark.parametrize("mounted", [False, True])
def test_private_allowlist_requires_both_project_and_github_id(
    publication, tmp_path, project, github_id, mounted
):
    _, store, audit, gh, _, args, conn = publication
    if project == _PROJECT:
        slug = "acme/other"
        repo = store.create_repository(
            conn, GitRepositoryCreate(project=slug, aifactory_project_id=project)
        )
        args.update(repository_id=repo.id, repository_url=f"https://github.com/{slug}")
    else:
        slug = gh.metadata["full_name"]
        store.update_repository(
            args["repository_id"], GitRepositoryUpdate(aifactory_project_id=project)
        )
    args.update(project_id=project, github_repository_id=github_id)
    requests = []

    def github(request):
        requests.append(request)
        assert request.url.path == f"/repos/{slug}"
        return httpx.Response(
            200,
            json={
                **gh.metadata,
                "id": github_id,
                "full_name": slug,
                "html_url": args["repository_url"],
            },
        )

    transport = httpx.MockTransport(github)
    unrestricted = NotesPublicationService(store, audit, {}, transport)
    assert unrestricted.destination(_destination_args(args))["github_repository_id"] == github_id
    token_file = None
    if mounted:
        token_file = tmp_path / "github-token"
        token_file.write_text(_NOTES_TOKEN, encoding="utf-8")
    restricted = NotesPublicationService(
        store,
        audit,
        {},
        transport,
        private_allowlist={_PROJECT: [_NOTES_REPO_ID]},
        github_token_file=token_file,
    )
    assert restricted.destination(_destination_args(args)) == {
        "error": "notes publication unavailable"
    }
    assert restricted.publish(args) == {"outcome": "refused", **_only_id(args)}
    checked = 1 if mounted and project != _PROJECT else 3
    assert [request.method for request in requests] == ["GET"] * checked
    assert _saved(store, args) is None


@pytest.mark.parametrize(
    "metadata",
    [
        {"id": _NOTES_REPO_ID + 1},
        {"visibility": "public", "private": False},
        {"visibility": "internal", "private": True},
        {"visibility": None},
    ],
)
@pytest.mark.parametrize("mounted", [False, True])
def test_private_destination_changes_after_preview_refuse_without_writes(
    publication, request, metadata, mounted
):
    _, store, audit, gh, _, args, _ = publication
    service = (
        request.getfixturevalue("mounted_publication")[0]
        if mounted
        else NotesPublicationService(
            store,
            audit,
            {},
            httpx.MockTransport(gh.handler),
            private_allowlist={_PROJECT: [_NOTES_REPO_ID]},
        )
    )
    assert service.destination(_destination_args(args))["visibility"] == "private"
    gh.metadata.update(metadata)
    assert service.destination(_destination_args(args)) == {
        "error": "notes publication unavailable"
    }
    assert service.publish(args) == {"outcome": "refused", **_only_id(args)}
    assert [request.method for request in gh.requests] == ["GET"] * 3
    assert _saved(store, args) is None


def test_refuses_environment_credential_and_project_alias_without_access(publication):
    _, store, audit, gh, service, args, conn = publication
    assert service.publish({**args, "project_id": _PROJECT.upper()})["outcome"] == "refused"
    store.clear_connection_credential(conn)
    assert service.publish(args)["outcome"] == "refused"
    assert service.destination(_destination_args(args)) == {
        "error": "notes publication unavailable"
    }
    assert not gh.requests and not audit.audit.list() and _saved(store, args) is None


@pytest.mark.parametrize(
    "field,bad",
    [
        ("github_repository_id", 1),
        ("repository_url", "https://github.com/acme/other"),
        ("visibility", "public"),
    ],
)
def test_preview_binding_must_match_publish(publication, field, bad):
    _, store, _, gh, service, args, _ = publication
    assert service.publish({**args, field: bad})["outcome"] == "refused"
    assert not gh.mutations and _saved(store, args) is None


def test_changed_and_foreign_operation_ids_have_no_credential_or_provider_effect(publication):
    url, store, audit, gh, service, args, _ = publication
    assert service.publish(args)["outcome"] == "succeeded"
    count, events = len(gh.requests), audit.audit.list()
    saved = _saved(store, args)
    changed = "different notes"
    assert service.publish(
        {**args, "content": changed, "content_sha256": sha256(changed.encode()).hexdigest()}
    ) == {"outcome": "refused", **_only_id(args)}
    foreign = NotesPublicationService(
        CardStore(url, create=False).scoped("foreign"), audit, {}, httpx.MockTransport(gh.handler)
    )
    unknown = service.status({"operation_id": str(uuid4())})
    assert unknown == {"outcome": "unconfirmed"}
    assert foreign.status(_only_id(args)) == unknown
    assert service.status({**_only_id(args), "content": _NOTES_MARKDOWN}) == unknown
    assert len(gh.requests) == count and audit.audit.list() == events
    assert _saved(store, args) == saved


def test_membership_loss_blocks_status_before_credential_reads(publication):
    _, store, audit, gh, service, args, _ = publication
    assert service.publish(args)["outcome"] == "succeeded"
    store.update_repository(args["repository_id"], GitRepositoryUpdate(aifactory_project_id=None))
    count, events = len(gh.requests), audit.audit.list()
    assert service.status(_only_id(args)) == {"outcome": "unconfirmed"}
    assert len(gh.requests) == count and audit.audit.list() == events


@pytest.mark.parametrize(
    "stage", ["branch-identity", "branch-visibility", "branch-policy", "before-file", "before-pr"]
)
def test_revalidates_destination_before_each_write(publication, stage):
    _, store, audit, gh, _, args, _ = publication
    private_allowlist = {_PROJECT: [_NOTES_REPO_ID]}
    service = NotesPublicationService(
        store,
        audit,
        {},
        httpx.MockTransport(gh.handler),
        private_allowlist=private_allowlist,
    )

    def after_mutation(name):
        if name == "branch" and stage == "before-file":
            store.update_repository(
                args["repository_id"], GitRepositoryUpdate(aifactory_project_id=None)
            )
        elif name == "file" and stage == "before-pr":
            gh.metadata.update(visibility="public", private=False)

    def before_request(request):
        if not request.url.path.endswith("/pulls"):
            return
        if stage == "branch-identity":
            gh.metadata.update(id=_NOTES_REPO_ID + 1)
        elif stage == "branch-visibility":
            gh.metadata.update(visibility="public", private=False)
        elif stage == "branch-policy":
            private_allowlist.clear()

    gh.after_mutation = after_mutation
    gh.before_request = before_request
    expected = {
        "branch-identity": ("no-write", []),
        "branch-visibility": ("no-write", []),
        "branch-policy": ("no-write", []),
        "before-file": ("unconfirmed", ["branch"]),
        "before-pr": ("unconfirmed", ["branch", "file"]),
    }
    outcome, writes = expected[stage]
    assert service.publish(args)["outcome"] == outcome
    assert gh.mutations == writes
    assert _saved(store, args)["claimed_path"] == (_NOTES_PATH if writes else None)


@pytest.mark.parametrize("step", ["branch", "file", "pr"])
def test_lost_reply_reconciles_after_restart_without_retrying(publication, step):
    url, store, audit, gh, service, args, _ = publication
    gh.lose_reply = step
    assert service.publish(args) == {"outcome": "unconfirmed", **_only_id(args)}
    if step == "pr":
        gh.pr.update(state="closed", merged=True)
        gh.branch_sha = None
    after = _saved(store, args)
    restarted = NotesPublicationService(
        CardStore(url, create=False).scoped(_TENANT), audit, {}, httpx.MockTransport(gh.handler)
    )
    status = restarted.status(_only_id(args))
    assert status["outcome"] == ("succeeded" if step == "pr" else "unconfirmed")
    assert restarted.publish(args) == status
    assert _saved(store, args) == after
    assert after["claimed_path"] == _NOTES_PATH
    assert gh.mutations == ["branch", "file", "pr"][: ["branch", "file", "pr"].index(step) + 1]


def test_alias_contends_and_never_returns_foreign_result(publication):
    _, store, _, gh, service, args, conn = publication
    alias = store.create_repository(
        conn, GitRepositoryCreate(project="ACME/widgets", aifactory_project_id=_PROJECT)
    )
    assert service.publish(args)["outcome"] == "succeeded"
    other = {**args, "repository_id": alias.id, "operation_id": str(uuid4())}
    expected = {"outcome": "conflict", **_only_id(other)}
    assert service.publish(other) == expected
    assert service.status(_only_id(other)) == expected
    assert service.publish(other) == expected
    assert gh.mutations == ["branch", "file", "pr"]


@pytest.mark.parametrize("problem", ["file", "pull", "operational"])
def test_definite_preflight_no_write_releases_claim(publication, problem):
    _, store, _, gh, service, args, _ = publication
    if problem == "file":
        gh.path_on_base = True
    elif problem == "pull":
        gh.pr = gh.pull()
    else:
        gh.overrides["/pulls"] = lambda _req: httpx.Response(
            502, json={"error": f"{_NOTES_TOKEN}: {_NOTES_MARKDOWN}"}
        )
    outcome = "no-write" if problem == "operational" else "conflict"
    expected = {"outcome": outcome, **_only_id(args)}
    assert service.publish(args) == expected
    assert service.status(_only_id(args)) == expected
    assert _saved(store, args)["claimed_path"] is None
    gh.path_on_base = False
    gh.pr = None
    gh.overrides.clear()
    assert service.publish(args) == expected
    assert not gh.mutations
    assert service.publish({**args, "operation_id": str(uuid4())})["outcome"] == "succeeded"


def test_database_failure_before_claim_has_no_dispatch(publication, monkeypatch):
    _, store, _, gh, service, args, _ = publication

    def failed(*_):
        raise RuntimeError(f"{_NOTES_TOKEN}: {_NOTES_MARKDOWN}")

    monkeypatch.setattr(NotesPublicationStore, "claim", failed)
    assert service.publish(args) == {"outcome": "unconfirmed", **_only_id(args)}
    assert _saved(store, args) is None and not gh.mutations


def test_status_can_migrate_stored_credential_without_changing_publication(
    publication, monkeypatch
):
    _, store, audit, gh, service, args, conn = publication
    assert service.publish(args)["outcome"] == "succeeded"
    saved = _saved(store, args)
    assert store.credential_row(conn).key_version == "v1"
    monkeypatch.setattr(
        cards_module, "get_settings", lambda: Settings(credential_key=f"{_V2},{_V1}")
    )
    audit_count = len(audit.audit.list())
    statements = []

    def capture(_conn, _cursor, statement, _params, _context, _many):
        statements.append(statement)

    event.listen(store._engine, "before_cursor_execute", capture)
    try:
        assert service.status(_only_id(args))["outcome"] == "succeeded"
    finally:
        event.remove(store._engine, "before_cursor_execute", capture)
    assert any("UPDATE tenant_git_credential" in statement for statement in statements)
    assert all(
        statement.startswith("SELECT")
        for statement in statements
        if "notes_publications" in statement
    )
    assert store.credential_row(conn).key_version == "v2"
    events = audit.audit.list()
    assert len(events) == audit_count + 1 and events[0].kind == "read_git_credential"
    assert _saved(store, args) == saved
    assert gh.mutations == ["branch", "file", "pr"]


def test_status_mints_cold_github_app_token_through_existing_install_flow(publication, monkeypatch):
    url, store, audit, gh, service, args, conn = publication
    assert service.publish(args)["outcome"] == "succeeded"
    saved = _saved(store, args)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    settings = Settings(github_app_id="12345", github_app_private_key=pem)
    monkeypatch.setattr(cards_module, "get_settings", lambda: settings)
    store.record_install(conn, "github", installation_id="4545", account="acme")
    mints = []

    def mint(request):
        assert request.method == "POST"
        assert str(request.url) == "https://api.github.com/app/installations/4545/access_tokens"
        assert not request.content and request.headers["Authorization"].startswith("Bearer ey")
        mints.append(request.url.path)
        return httpx.Response(
            201, json={"token": _NOTES_TOKEN, "expires_at": "2099-01-01T00:00:00Z"}
        )

    monkeypatch.setattr(git_install, "HTTP_TRANSPORT", httpx.MockTransport(mint))
    git_install.forget_token(_TENANT, conn)
    try:
        restarted = NotesPublicationService(
            CardStore(url, create=False).scoped(_TENANT), audit, {}, httpx.MockTransport(gh.handler)
        )
        audit_count = len(audit.audit.list())
        assert restarted.status(_only_id(args))["outcome"] == "succeeded"
        assert len(mints) == 1 and len(audit.audit.list()) == audit_count
        assert _saved(store, args) == saved
        assert gh.mutations == ["branch", "file", "pr"]
    finally:
        git_install.forget_token(_TENANT, conn)


def test_each_write_has_committed_phase_and_verified_head(publication):
    _, store, _, gh, service, args, _ = publication

    def assert_durable(request):
        if request.method in ("POST", "PUT"):
            saved = _saved(store, args)
            assert saved["claimed_path"] == _NOTES_PATH
            phase = {"POST": "branch_dispatched", "PUT": "file_dispatched"}[request.method]
            if request.url.path.endswith("/pulls"):
                phase = "pr_dispatched"
                assert saved["head_sha"] == "b" * 40
            assert saved["phase"] == phase

    gh.before_request = assert_durable
    assert service.publish(args)["outcome"] == "succeeded"


def test_same_path_pr_opened_after_file_creation_blocks_pr_dispatch(publication):
    _, store, _, gh, service, args, _ = publication

    def external_pull_request(step):
        if step == "file":
            gh.pr = gh.pull()

    gh.after_mutation = external_pull_request
    assert service.publish(args) == {"outcome": "unconfirmed", **_only_id(args)}
    assert service.status(_only_id(args)) == {"outcome": "unconfirmed", **_only_id(args)}
    assert _saved(store, args)["claimed_path"] == _NOTES_PATH
    assert gh.mutations == ["branch", "file"]
