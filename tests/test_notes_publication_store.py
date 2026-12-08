"""Publication claim constraints on isolated SQLite connections."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from cfactory.cards import CardStore
from cfactory.db import alembic_config
from cfactory.notes_publication_store import NotesPublicationRow
from sqlalchemy import create_engine, inspect, text


def _row(operation_id: str, repository_id: int) -> NotesPublicationRow:
    return NotesPublicationRow(
        actor="test-actor",
        operation_id=operation_id,
        fingerprint="d" * 64,
        project_id="project",
        repository_id=repository_id,
        connection_id=7,
        host="github.com",
        github_repository_id=4294967297,
        repository_url="https://github.com/acme/widgets",
        visibility="private",
        path="standups/2026-11-30.md",
        content_sha256="d" * 64,
        branch="cfactory/standup-notes/2026-11-30",
        base_branch="main",
        base_sha="a" * 40,
    )


@pytest.fixture
def db_url(tmp_path):
    return f"sqlite:///{tmp_path / 'notes.db'}"


@pytest.mark.parametrize("same_operation", [False, True])
def test_independent_claims_allow_only_one_owner(db_url, same_operation):
    original = CardStore(db_url).scoped("test")
    other = CardStore(db_url, create=False).scoped("test" if same_operation else "other")
    barrier = Barrier(2)

    def claim(store, operation, repo):
        barrier.wait(timeout=5)
        return store.notes_publications().claim(_row(operation, repo))

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(claim, original, "one", 1)
        second = pool.submit(claim, other, "one" if same_operation else "two", 2)
        results = [first.result(timeout=10), second.result(timeout=10)]
    assert sum(owner for _, owner in results) == 1
    saved = [row for row, _ in results]
    if same_operation:
        assert saved[0].id == saved[1].id
        assert saved[0].repository_id == saved[1].repository_id
    else:
        assert {row.phase for row in saved} == {"claimed", "conflict"}
        assert {row.repository_id for row in saved} == {1, 2}
        assert {row.claimed_path for row in saved} == {None, "standups/2026-11-30.md"}
        assert other.notes_publications().get("one") is None
        assert original.notes_publications().get("two") is None


def test_no_write_release_retains_history_and_dispatched_claim_survives_restart(db_url):
    ledger = CardStore(db_url).scoped("test").notes_publications()
    first, owner = ledger.claim(_row("one", 1))
    assert owner
    stale = ledger.get("one")
    ledger.advance(first, "no-write")
    assert ledger.get("one").claimed_path is None
    assert ledger.get("one").phase == "no-write"
    with pytest.raises(ValueError, match="invalid publication transition"):
        ledger.advance(stale, "branch_dispatched")
    assert not ledger.claim(_row("one", 1))[1]

    second, owner = ledger.claim(_row("two", 2))
    assert owner
    ledger.advance(second, "branch_dispatched")
    with pytest.raises(ValueError, match="invalid publication transition"):
        ledger.advance(second, "no-write")

    reopened = CardStore(db_url, create=False).scoped("test").notes_publications()
    assert reopened.get("one").phase == "no-write"
    assert reopened.get("two").phase == "branch_dispatched"
    assert not reopened.claim(_row("three", 3))[1]
    assert reopened.get("three").phase == "conflict"


def test_alembic_upgrade_adds_one_head_and_matches_create_all(db_url, tmp_path):
    created_url = f"sqlite:///{tmp_path / 'created.db'}"
    CardStore(created_url)
    config = alembic_config(db_url)
    assert ScriptDirectory.from_config(config).get_heads() == ["4a9f3e6b21c8"]
    command.upgrade(config, "9c2f6a41d8e5")
    migrated = create_engine(db_url)
    created = create_engine(created_url)
    name = NotesPublicationRow.__tablename__
    assert not inspect(migrated).has_table(name)
    migrated.dispose()
    command.upgrade(config, "head")
    assert inspect(migrated).get_unique_constraints(name) == inspect(
        created
    ).get_unique_constraints(name)
    store = CardStore(db_url, create=False).notes_publications()
    assert store.claim(_row("same-path", 1))[1]
    assert not store.claim(_row("different-operation", 2))[1]
    migrated.dispose()
    created.dispose()


def test_card_project_migration_backfills_only_same_tenant_repository(db_url):
    config = alembic_config(db_url)
    command.upgrade(config, "a61fbc2d849e")
    engine = create_engine(db_url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO git_repository (id, tenant_id, connection_id, project,"
                " aifactory_project_id) VALUES"
                " (1, 'default', 1, 'acme/linked', 'proj-one'),"
                " (2, 'default', 1, 'acme/unlinked', NULL),"
                " (3, 'other', 2, 'acme/foreign', 'proj-other')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO cards (card_key, title, acceptance_criteria, repository_id,"
                " created_at, updated_at) VALUES"
                " ('linked', 't', '[]', 1, '2026-01-01', '2026-01-01'),"
                " ('unlinked', 't', '[]', 2, '2026-01-01', '2026-01-01'),"
                " ('foreign', 't', '[]', 3, '2026-01-01', '2026-01-01'),"
                " ('no-repo', 't', '[]', NULL, '2026-01-01', '2026-01-01')"
            )
        )

    command.upgrade(config, "head")
    with engine.connect() as conn:
        assert dict(
            conn.execute(text("SELECT card_key, project_id FROM cards")).tuples().all()
        ) == {
            "linked": "proj-one",
            "unlinked": None,
            "foreign": None,
            "no-repo": None,
        }
    indexes = {i["name"]: i["column_names"] for i in inspect(engine).get_indexes("cards")}
    assert indexes["ix_cards_tenant_id_project_id"] == ["tenant_id", "project_id"]

    command.downgrade(config, "a61fbc2d849e")
    assert "project_id" not in {c["name"] for c in inspect(engine).get_columns("cards")}
    assert "ix_cards_tenant_id_project_id" not in {
        i["name"] for i in inspect(engine).get_indexes("cards")
    }
    engine.dispose()
