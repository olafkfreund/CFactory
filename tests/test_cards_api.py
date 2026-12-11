"""Planning-card CRUD API (RFC-0019 Phase 1, #302).

Covers the five contract points: a CRUD round-trip, tenant isolation (tenant A
can neither read nor modify tenant B's card), write-scope enforcement on every
mutation (a read-only key is insufficient), an audit entry per mutation, and
PATCH driving both the board move (status) and the reprioritise (priority).

The keystore is process-global (the enforcement middleware can't use the
``keystore_dep`` override), so the scope tests configure it via ``set_keys`` and
an autouse fixture restores OPEN mode.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from alembic import command
from cfactory import api_deps, app as app_module, card_ops, cards as cards_module, config, db, mcp
from cfactory.app import audit_dep, cards_store_dep, create_app
from cfactory.audit import AuditStore
from cfactory.auth import reset_keystore, set_keys
from cfactory.cards import CardCreate, CardStore
from cfactory.config import Settings
from cfactory.git_connections import GitConnectionCreate, GitRepositoryCreate
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text

# Not a credential: the HMAC anchor for the temp audit chain in these tests.
_TEST_HMAC = "cards-test-hmac"

RW = {"k_rw": {"read", "write"}}
RO = {"k_ro": {"read"}}


@pytest.fixture
def cards(tmp_path):
    return CardStore(f"sqlite:///{tmp_path / 'cards.db'}")


@pytest.fixture
def audit(tmp_path):
    return AuditStore(f"sqlite:///{tmp_path / 'audit.db'}", hmac_secret=_TEST_HMAC)


@pytest.fixture
def client(cards, audit):
    app = create_app()
    app.dependency_overrides[cards_store_dep] = lambda: cards
    app.dependency_overrides[audit_dep] = lambda: audit
    return TestClient(app)


@pytest.fixture(autouse=True)
def _restore_keystore():
    yield
    reset_keystore()


def _tenant_client(monkeypatch, cards, audit) -> TestClient:
    """A client wired to the REAL cards_store_dep with multi-tenancy forced on,
    so X-Tenant-Id actually scopes the store."""
    settings = Settings(multi_tenant=True)
    monkeypatch.setattr(api_deps, "get_settings", lambda: settings)
    monkeypatch.setattr(api_deps, "get_cards_store", lambda: cards)
    app = create_app()
    app.dependency_overrides[audit_dep] = lambda: audit
    return TestClient(app)


# ── CRUD round-trip ──────────────────────────────────────────────────────────


def test_crud_round_trip(client):
    created = client.post(
        "/api/cards",
        json={
            "card_key": "FCT-42",
            "title": "Ship the planning board",
            "acceptance_criteria": ["cards persist", "REST CRUD works"],
            "status": "ready",
            "priority": 2,
            "tier": "medium",
            "assignee": "aifactory",
            "milestone": "v1",
        },
    )
    assert created.status_code == 201
    body = created.json()
    assert body["card_key"] == "FCT-42"
    assert body["acceptance_criteria"] == ["cards persist", "REST CRUD works"]
    assert body["correlation_key"] is None  # planned, not yet in the factory
    assert body["project_id"] is None

    assert client.get("/api/cards/FCT-42").json()["title"] == "Ship the planning board"

    listed = client.get("/api/cards").json()
    assert listed["count"] == 1
    assert listed["cards"][0]["card_key"] == "FCT-42"

    patched = client.patch("/api/cards/FCT-42", json={"title": "Ship it", "correlation_key": "302"})
    assert patched.status_code == 200
    assert patched.json()["title"] == "Ship it"
    assert patched.json()["correlation_key"] == "302"  # now joins work_items

    deleted = client.delete("/api/cards/FCT-42")
    assert deleted.json()["deleted"] is True
    assert client.get("/api/cards/FCT-42").status_code == 404
    assert client.get("/api/cards").json()["count"] == 0


def test_unknown_card_is_404(client):
    assert client.get("/api/cards/nope").status_code == 404
    assert client.patch("/api/cards/nope", json={"status": "done"}).status_code == 404
    deleted = client.delete("/api/cards/nope")
    assert deleted.status_code == 404


@pytest.mark.parametrize("surface", ["rest", "mcp"])
def test_create_uses_resolved_repository_project(client, cards, audit, monkeypatch, surface):
    connection = cards.create_connection(GitConnectionCreate(provider="github"))
    cards.create_repository(
        connection.id, GitRepositoryCreate(project="acme/default", aifactory_project_id="default")
    )
    repo = cards.create_repository(
        connection.id, GitRepositoryCreate(project="acme/widgets", aifactory_project_id="widgets")
    )
    args = {"title": "t", "repository_id": repo.id}
    headers = {"Authorization": "Bearer k_rw"}
    set_keys(RW)
    if surface == "rest":
        response = client.post("/api/cards", json=args, headers=headers)
        assert response.status_code == 201, response.text
        card = response.json()
    else:
        monkeypatch.setattr(mcp, "cards_store_dep", lambda _tenant=None: cards)
        monkeypatch.setattr(mcp, "get_audit_store", lambda: audit)
        monkeypatch.delenv("CFACTORY_MCP_SECRET", raising=False)
        config.reset_settings()
        response = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "cfactory_create_card", "arguments": args},
            },
        )
        assert response.status_code == 200, response.text
        card = json.loads(response.json()["result"]["content"][0]["text"])
    assert card["project_id"] == "widgets"
    assert client.get(f"/api/cards/{card['card_key']}", headers=headers).json()["project_id"] == (
        "widgets"
    )


def test_duplicate_card_key_is_409(client):
    client.post("/api/cards", json={"card_key": "FCT-1", "title": "one"})
    dup = client.post("/api/cards", json={"card_key": "FCT-1", "title": "again"})
    assert dup.status_code == 409


def test_card_key_is_assigned_when_omitted(client):
    first = client.post("/api/cards", json={"title": "no key given"}).json()
    second = client.post("/api/cards", json={"title": "nor here"}).json()
    assert first["card_key"] == "FCT-1"
    assert second["card_key"] == "FCT-2"


def test_invalid_status_is_rejected(client):
    resp = client.post("/api/cards", json={"card_key": "FCT-9", "title": "t", "status": "wat"})
    assert resp.status_code == 422


# ── a blank acceptance criterion is not a criterion (#324) ───────────────────


@pytest.mark.parametrize("blank", ["", "   ", "\t"])
def test_a_blank_acceptance_criterion_is_refused_on_create(client, blank):
    """When a `ready` card dispatches these become the RFC-0002 task contract's
    acceptance criteria, and a blank one is satisfied by anything - a green
    verdict against nothing, which reads like a check that ran."""
    resp = client.post("/api/cards", json={"title": "t", "acceptance_criteria": ["real", blank]})

    assert resp.status_code == 422
    assert "acceptance_criteria" in resp.text
    assert client.get("/api/cards").json()["count"] == 0


def test_a_blank_acceptance_criterion_is_refused_on_patch(client):
    client.post("/api/cards", json={"card_key": "FCT-1", "title": "t"})

    resp = client.patch("/api/cards/FCT-1", json={"acceptance_criteria": [""]})

    assert resp.status_code == 422
    assert client.get("/api/cards/FCT-1").json()["acceptance_criteria"] == []


def test_real_criteria_still_round_trip_and_an_empty_list_is_still_legal(client):
    """The other direction, and the two shapes the rule must NOT refuse: an
    empty list (legal while planning - the contract says so) and entries with
    ordinary internal whitespace."""
    created = client.post(
        "/api/cards",
        json={"card_key": "FCT-3", "title": "t", "acceptance_criteria": ["  the board loads  "]},
    )
    assert created.status_code == 201
    # Trimmed, not rejected: `strip_whitespace` runs before the length bound.
    assert created.json()["acceptance_criteria"] == ["the board loads"]

    assert client.post("/api/cards", json={"title": "planning"}).status_code == 201
    empty = client.post(
        "/api/cards", json={"card_key": "FCT-5", "title": "t", "acceptance_criteria": []}
    )
    assert empty.status_code == 201
    assert empty.json()["acceptance_criteria"] == []


# ── unknown fields are rejected, not dropped (#322) ──────────────────────────


@pytest.mark.parametrize("field", ["tenant_id", "project_id"])
def test_a_server_owned_field_in_a_create_body_is_refused(client, field):
    resp = client.post("/api/cards", json={"title": "t", field: "someone-else"})

    assert resp.status_code == 422
    assert field in resp.text
    # And the write did not half-happen: nothing was created from the rest.
    assert client.get("/api/cards").json()["count"] == 0


def test_a_misspelled_field_in_a_patch_body_is_refused(client):
    """The case that costs a human an afternoon: `assignees` for `assignee`,
    answered 200 with nothing changed.

    The body carries a VALID field beside the typo on purpose. `{"assignees":
    "olaf"}` alone would also be refused with `extra="ignore"` restored -- the
    minProperties guard below would catch the resulting empty patch -- so a
    single-key body cannot tell the two rules apart, and this test would pass
    while the rule it names was gone.
    """
    client.post("/api/cards", json={"card_key": "FCT-1", "title": "t"})

    resp = client.patch("/api/cards/FCT-1", json={"milestone": "v1", "assignees": "olaf"})

    assert resp.status_code == 422
    assert "assignees" in resp.text
    # Not half-applied either: the valid field beside the typo did not land.
    body = client.get("/api/cards/FCT-1").json()
    assert body["assignee"] is None
    assert body["milestone"] is None


def test_a_body_of_only_known_fields_still_works(client):
    """The other direction. `extra="forbid"` must reject the unknown key and
    nothing else -- every field the model declares still round-trips, including
    the two POST accepts that read like server-owned ones and are not."""
    resp = client.post(
        "/api/cards",
        json={
            "card_key": "FCT-7",
            "title": "t",
            "description": "body",
            "acceptance_criteria": ["a"],
            # `backlog`, not `ready`: creating straight into `ready` with a tier
            # IS the dispatch trigger, and this test is about the body shape.
            "status": "backlog",
            "priority": 3,
            "tier": "low",
            "assignee": "olaf",
            "milestone": "m1",
            "correlation_key": "corr-1",
            "issue_ref": "o/r#1",
            "repository_id": None,
        },
    )

    assert resp.status_code == 201, resp.text
    assert resp.json()["correlation_key"] == "corr-1"
    assert client.patch("/api/cards/FCT-7", json={"status": "done"}).status_code == 200


def test_an_empty_patch_body_is_refused(client):
    """The contract's `minProperties: 1`. An empty PATCH used to be accepted and
    then apply nothing, because the route uses `exclude_unset`."""
    client.post("/api/cards", json={"card_key": "FCT-2", "title": "t"})

    resp = client.patch("/api/cards/FCT-2", json={})

    assert resp.status_code == 422
    assert "at least one field" in resp.text
    # A one-field PATCH is still a PATCH.
    assert client.patch("/api/cards/FCT-2", json={"priority": 9}).status_code == 200


# ── PATCH: move + reprioritise ───────────────────────────────────────────────


def test_patch_moves_and_reprioritises(client):
    client.post("/api/cards", json={"card_key": "FCT-7", "title": "t", "priority": 5})

    moved = client.patch("/api/cards/FCT-7", json={"status": "in_progress"})
    assert moved.json()["status"] == "in_progress"
    assert moved.json()["priority"] == 5  # untouched fields survive a partial PATCH

    reprioritised = client.patch("/api/cards/FCT-7", json={"priority": 1})
    assert reprioritised.json()["priority"] == 1
    assert reprioritised.json()["status"] == "in_progress"


def test_list_orders_by_priority_and_filters(client):
    client.post("/api/cards", json={"card_key": "A", "title": "a", "priority": 9})
    client.post(
        "/api/cards",
        json={
            "card_key": "B",
            "title": "b",
            "priority": 1,
            "status": "done",
            "milestone": "v1",
            "assignee": "olaf",
            "tier": "hard",
        },
    )
    assert [c["card_key"] for c in client.get("/api/cards").json()["cards"]] == ["B", "A"]

    for query in ("status=done", "milestone=v1", "assignee=olaf", "tier=hard"):
        found = client.get(f"/api/cards?{query}").json()
        assert [c["card_key"] for c in found["cards"]] == ["B"], query
    assert client.get("/api/cards?status=backlog").json()["count"] == 1


# ── tenant isolation ─────────────────────────────────────────────────────────


def test_tenant_cannot_read_or_modify_another_tenants_card(monkeypatch, cards, audit):
    client = _tenant_client(monkeypatch, cards, audit)
    acme = {"X-Tenant-Id": "acme"}
    globex = {"X-Tenant-Id": "globex"}

    client.post("/api/cards", json={"card_key": "FCT-1", "title": "acme secret"}, headers=acme)

    # Read: invisible in the list and a 404 on detail.
    assert client.get("/api/cards", headers=globex).json()["count"] == 0
    assert client.get("/api/cards/FCT-1", headers=globex).status_code == 404
    # Modify: neither PATCH nor DELETE can reach across the partition.
    patched = client.patch("/api/cards/FCT-1", json={"title": "pwned"}, headers=globex)
    assert patched.status_code == 404
    refused = client.delete("/api/cards/FCT-1", headers=globex)
    assert refused.status_code == 404

    # The owner still sees it, unmodified.
    owned = client.get("/api/cards/FCT-1", headers=acme)
    assert owned.status_code == 200
    assert owned.json()["title"] == "acme secret"
    assert owned.json()["tenant_id"] == "acme"


def test_same_card_key_may_exist_in_two_tenants(monkeypatch, cards, audit):
    client = _tenant_client(monkeypatch, cards, audit)
    for tenant in ("acme", "globex"):
        resp = client.post(
            "/api/cards",
            json={"card_key": "FCT-1", "title": f"{tenant} card"},
            headers={"X-Tenant-Id": tenant},
        )
        assert resp.status_code == 201, tenant
    assert (
        client.get("/api/cards/FCT-1", headers={"X-Tenant-Id": "acme"}).json()["title"]
        == "acme card"
    )


# ── write scope on every mutation ────────────────────────────────────────────


def _mutations(client):
    """(label, response) for each mutating endpoint, called with a read-only key."""
    ro = {"Authorization": "Bearer k_ro"}
    return [
        ("POST", client.post("/api/cards", json={"card_key": "X", "title": "t"}, headers=ro)),
        ("PATCH", client.patch("/api/cards/FCT-1", json={"status": "done"}, headers=ro)),
        ("DELETE", client.delete("/api/cards/FCT-1", headers=ro)),
    ]


def test_read_key_cannot_mutate_any_card_endpoint(client):
    client.post("/api/cards", json={"card_key": "FCT-1", "title": "t"})  # seeded in OPEN mode
    set_keys(RO)
    for label, resp in _mutations(client):
        assert resp.status_code == 403, f"{label} accepted a read-only key"
    # ...and the card was not touched.
    survived = client.get("/api/cards/FCT-1", headers={"Authorization": "Bearer k_ro"})
    assert survived.status_code == 200
    assert survived.json()["title"] == "t"


def test_write_key_may_mutate(client):
    set_keys(RW)
    rw = {"Authorization": "Bearer k_rw"}
    created = client.post("/api/cards", json={"card_key": "FCT-1", "title": "t"}, headers=rw)
    assert created.status_code == 201
    assert client.patch("/api/cards/FCT-1", json={"status": "done"}, headers=rw).status_code == 200
    deleted = client.delete("/api/cards/FCT-1", headers=rw)
    assert deleted.status_code == 200


def test_no_key_at_all_is_401(client):
    set_keys(RW)
    assert client.get("/api/cards").status_code == 401
    assert client.post("/api/cards", json={"card_key": "X", "title": "t"}).status_code == 401


# ── audit chain ──────────────────────────────────────────────────────────────


def test_every_mutation_appends_an_audit_entry(client, audit):
    assert audit.list() == []

    client.post("/api/cards", json={"card_key": "FCT-3", "title": "t"})
    client.patch("/api/cards/FCT-3", json={"status": "ready"})
    client.delete("/api/cards/FCT-3")

    entries = list(reversed(audit.list()))  # list() is newest-first
    assert [e.kind for e in entries] == ["create_card", "update_card", "delete_card"]
    assert {e.correlation_key for e in entries} == {"FCT-3"}
    assert all(e.target_service == "cfactory" and e.ok for e in entries)
    assert audit.verify() == []  # the HMAC chain is intact


def test_reads_and_failed_mutations_are_not_audited(client, audit):
    client.get("/api/cards")
    client.get("/api/cards/nope")
    client.patch("/api/cards/nope", json={"status": "done"})
    client.delete("/api/cards/nope")
    assert audit.list() == []


@pytest.fixture
def old_repository_schema(tmp_path):
    url = f"sqlite:///{tmp_path / 'old.db'}"
    command.upgrade(db.alembic_config(url), "c42a1e7b9d55")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO git_connection (id, tenant_id, provider)
                VALUES (1, 'default', 'github'), (2, 'default', 'gitlab'), (3, 'other', 'github')
                """
            )
        )
        conn.execute(
            text(
                """
                INSERT INTO git_repository
                    (id, tenant_id, connection_id, project, work_item_project, aifactory_project_id)
                VALUES
                    (1, 'default', 1, 'acme/unique', 'acme/issues', 'prj-1'),
                    (2, 'default', 1, 'acme/ambiguous', NULL, 'prj-2'),
                    (3, 'default', 2, 'acme/ambiguous', NULL, 'prj-3'),
                    (4, 'other', 3, 'acme/foreign', NULL, 'prj-4'),
                    (5, 'other', 3, 'acme/unique', NULL, 'prj-5'),
                    (6, 'default', 1, 'acme/unassigned', NULL, NULL)
                """
            )
        )
    yield url, engine
    engine.dispose()


def test_registry_migration_backfills_only_unique_same_tenant_code_paths(old_repository_schema):
    url, engine = old_repository_schema
    # name, issue ref, old repo/project, expected repo/project
    cases = [
        ("unique", "acme/unique#1", None, None, 1, "prj-1"),
        ("ambiguous", "acme/ambiguous#1", None, "prj-2", None, "prj-2"),
        ("ambiguous-unset", "acme/ambiguous#2", None, None, None, None),
        ("foreign", "acme/foreign#1", None, None, None, None),
        ("assigned-mismatch", "acme/unique#2", None, "admin-project", None, "admin-project"),
        ("assigned-match", "acme/unique#3", None, "prj-1", 1, "prj-1"),
        ("existing-repo", "acme/unique#4", 2, "prj-2", 2, "prj-2"),
        ("issue-side", "acme/issues#1", None, None, None, None),
        ("no-project", "acme/unassigned#1", None, None, 6, None),
        ("no-issue", None, None, None, None, None),
    ]
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO cards (card_key, title, issue_ref, repository_id, project_id,
                                   acceptance_criteria, created_at, updated_at)
                VALUES (:name, :name, :ref, :repo, :project, '[]', CURRENT_TIMESTAMP,
                        CURRENT_TIMESTAMP)
                """
            ),
            [
                {"name": name, "ref": ref, "repo": repo, "project": project}
                for name, ref, repo, project, _, _ in cases
            ],
        )

    assert db.bootstrap_schema(url) == "upgraded"
    with engine.connect() as conn:
        cards = conn.execute(text("SELECT card_key, repository_id, project_id FROM cards"))
        assert {name: (repo, project) for name, repo, project in cards} == {
            name: (repo, project) for name, _, _, _, repo, project in cases
        }
        defaults = conn.execute(text("SELECT DISTINCT import_enabled, source FROM git_repository"))
        assert defaults.all() == [(True, "manual")]


def test_app_boot_adds_registry_columns_to_old_unstamped_schema(old_repository_schema, monkeypatch):
    url, engine = old_repository_schema
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE alembic_version"))
    assert "source" not in {c["name"] for c in inspect(engine).get_columns("git_repository")}

    settings = Settings(
        database_url=url, subscribe_upstreams=False, live_progress=False, import_poll=False
    )
    monkeypatch.setattr(app_module, "get_settings", lambda: settings)
    monkeypatch.setattr(db, "get_settings", lambda: settings)
    monkeypatch.setattr(cards_module, "_cards_store", None)
    with TestClient(create_app()), engine.connect() as conn:
        defaults = conn.execute(text("SELECT DISTINCT import_enabled, source FROM git_repository"))
        assert defaults.all() == [(True, "manual")]


_ISSUE_WRITEBACK_COLUMNS = {
    "issue_state_wanted": ("VARCHAR(8)", True),
    "issue_state_rev": ("INTEGER", False),
    "issue_create_attempt": ("VARCHAR(36)", True),
    "issue_create_target": ("VARCHAR(512)", True),
    "issue_create_started_at": ("DATETIME", True),
}


@pytest.mark.parametrize("stamped", [True, False], ids=["migration", "old-schema-boot"])
def test_issue_writeback_columns_on_existing_cards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stamped: bool
) -> None:
    url = f"sqlite:///{tmp_path / 'old.db'}"
    config_ = db.alembic_config(url)
    previous = "d471b8e3f620"
    command.upgrade(config_, previous)
    engine = create_engine(url)
    insert_card = text(
        "INSERT INTO cards (card_key, title, acceptance_criteria, created_at, updated_at)"
        " VALUES (:key, 'Test card', '[]', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
    )
    try:
        with engine.begin() as conn:
            conn.execute(insert_card, {"key": "existing"})
            if not stamped:
                conn.execute(text("DROP TABLE alembic_version"))

        if stamped:
            command.upgrade(config_, "head")
        else:
            settings = Settings(
                database_url=url, subscribe_upstreams=False, live_progress=False, import_poll=False
            )
            monkeypatch.setattr(app_module, "get_settings", lambda: settings)
            monkeypatch.setattr(db, "get_settings", lambda: settings)
            monkeypatch.setattr(cards_module, "_cards_store", None)
            with TestClient(create_app()):
                card = cards_module.get_cards_store(settings).get("existing")
                assert card is not None
                assert _ISSUE_WRITEBACK_COLUMNS.keys().isdisjoint(card.model_dump())

        columns = {
            c["name"]: (str(c["type"]), c["nullable"]) for c in inspect(engine).get_columns("cards")
        }
        assert {
            name: columns.get(name) for name in _ISSUE_WRITEBACK_COLUMNS
        } == _ISSUE_WRITEBACK_COLUMNS
        with engine.begin() as conn:
            conn.execute(insert_card, {"key": "new"})
            rows = conn.execute(
                text(
                    "SELECT card_key, issue_state_wanted, issue_state_rev, issue_create_attempt,"
                    " issue_create_target, issue_create_started_at FROM cards ORDER BY card_key"
                )
            ).all()
            assert [tuple(row) for row in rows] == [
                ("existing", None, 0, None, None, None),
                ("new", None, 0, None, None, None),
            ]

        if stamped:
            command.downgrade(config_, previous)
            assert _ISSUE_WRITEBACK_COLUMNS.keys().isdisjoint(
                c["name"] for c in inspect(engine).get_columns("cards")
            )
            with engine.connect() as conn:
                assert conn.scalars(text("SELECT card_key FROM cards ORDER BY card_key")).all() == [
                    "existing",
                    "new",
                ]
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "patch",
    [
        {"repository_id": 123},
        {"issue_ref": None},
        {"issue_ref": ""},
        {"issue_ref": "acme/widgets#2"},
    ],
)
def test_tenant_mode_locks_tracked_issue_target(client, cards, monkeypatch, patch):
    card = cards.create(CardCreate(title="tracked", issue_ref="acme/widgets#1"))
    before = cards.get(card.card_key)
    monkeypatch.setattr(card_ops, "_github", lambda *_args: pytest.fail("upstream sync was called"))
    response = client.patch(f"/api/cards/{card.card_key}", json=patch)
    assert (response.status_code, response.json()) == (409, {"detail": "target_locked"})
    assert cards.get(card.card_key) == before


def test_patch_checks_issue_ref_after_acquiring_card_lock(client, cards, monkeypatch):
    card = cards.create(CardCreate(title="about to be tracked"))
    lock_card = cards._lock_card

    def attach_before_lock(session, card_key):
        cards.update(card_key, {"issue_ref": "acme/widgets#1"})
        lock_card(session, card_key)

    monkeypatch.setattr(cards, "_lock_card", attach_before_lock)
    monkeypatch.setattr(card_ops, "_github", lambda *_args: pytest.fail("upstream sync was called"))
    response = client.patch(f"/api/cards/{card.card_key}", json={"repository_id": 123})
    assert (response.status_code, response.json()) == (409, {"detail": "target_locked"})
    updated = cards.get(card.card_key)
    assert updated.issue_ref == "acme/widgets#1" and updated.repository_id is None


def test_patch_falls_back_to_locked_path_when_card_moved(client, cards, monkeypatch):
    card = cards.create(CardCreate(title="original", priority=5))
    real_update = CardStore.update
    injected = False
    prepare_calls: list[bool] = []

    def racing_update(self, card_key, changes, *, expected=None, prepare=None):
        nonlocal injected
        prepare_calls.append(prepare is not None)
        if expected is not None and not injected:
            injected = True
            real_update(self, card_key, {"title": "concurrent"})
        return real_update(self, card_key, changes, expected=expected, prepare=prepare)

    monkeypatch.setattr(CardStore, "update", racing_update)
    response = client.patch(f"/api/cards/{card.card_key}", json={"priority": 1})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["title"] == "concurrent"
    assert body["priority"] == 1
    assert injected
    assert prepare_calls == [False, True]
