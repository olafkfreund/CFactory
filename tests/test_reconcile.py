"""Store reconciliation: stale non-terminal stages are cleared when an upstream
no longer reports a task, so finished/removed tasks stop showing as running."""

from __future__ import annotations

import httpx
import pytest
from cfactory import registry, routes_projects
from cfactory.access import CardAccess
from cfactory.app import cards_store_dep, create_app
from cfactory.cards import CardStore
from cfactory.config import Settings
from cfactory.git_connections import GitConnectionCreate, GitRepositoryCreate, GitRepositoryUpdate
from cfactory.models import Service, ServiceState
from cfactory.projects import list_projects, resolve_project
from cfactory.registry import RegistryProject, RegistryRepository
from cfactory.store import WorkItemStore
from fastapi.testclient import TestClient


def _store():
    return WorkItemStore("sqlite://")  # in-memory


def test_reconcile_clears_stale_running_stage():
    s = _store()
    s.upsert_snapshot("7", Service.AIFACTORY, ServiceState(task_id="p:7", status="in_progress"))
    # Upstream now reports a different set — "p:7" is gone.
    cleared = s.reconcile_snapshot(Service.AIFACTORY, {"p:99"})
    assert cleared == 1
    assert s.get("7").aifactory.status is None


def test_reconcile_keeps_task_still_reported():
    s = _store()
    s.upsert_snapshot("7", Service.AIFACTORY, ServiceState(task_id="p:7", status="in_progress"))
    cleared = s.reconcile_snapshot(Service.AIFACTORY, {"p:7"})
    assert cleared == 0
    assert s.get("7").aifactory.status == "in_progress"


def test_reconcile_preserves_terminal_stage_even_if_absent():
    s = _store()
    s.upsert_snapshot("7", Service.AIFACTORY, ServiceState(task_id="p:7", status="done"))
    cleared = s.reconcile_snapshot(Service.AIFACTORY, set())  # not reported anymore
    assert cleared == 0
    assert s.get("7").aifactory.status == "done"  # completed history persists


def test_reconcile_keeps_review_only_if_still_reported():
    s = _store()
    s.upsert_snapshot("7", Service.AIFACTORY, ServiceState(task_id="p:7", status="human_review"))
    # Still reported → kept (awaiting a human, legitimately present).
    assert s.reconcile_snapshot(Service.AIFACTORY, {"p:7"}) == 0
    assert s.get("7").aifactory.status == "human_review"
    # No longer reported → gone → cleared.
    assert s.reconcile_snapshot(Service.AIFACTORY, set()) == 1
    assert s.get("7").aifactory.status is None


def test_reconcile_is_per_service():
    s = _store()
    s.upsert_snapshot("7", Service.AIFACTORY, ServiceState(task_id="ai:7", status="in_progress"))
    s.upsert_snapshot("7", Service.PFACTORY, ServiceState(task_id="pf:7", status="planning"))
    # Reconciling aifactory must not touch the pfactory stage.
    s.reconcile_snapshot(Service.AIFACTORY, set())
    wi = s.get("7")
    assert wi.aifactory.status is None
    assert wi.pfactory.status == "planning"


def test_prune_removes_orphan_duplicate_after_rekey():
    # An early poll keyed task 'p:6' under fallback 'af-6' (frozen failed); the
    # real GitHub-issue key '18' now reports the same task. The orphan must go.
    s = _store()
    s.upsert_snapshot("af-6", Service.AIFACTORY, ServiceState(task_id="p:6", status="failed"))
    s.upsert_snapshot("18", Service.AIFACTORY, ServiceState(task_id="p:6", status="in_progress"))
    affected = s.prune_duplicate_stages(Service.AIFACTORY, {"p:6": "18"})
    assert affected == 1
    assert s.get("af-6") is None  # orphan row deleted (no other stage)
    assert s.get("18").aifactory.status == "in_progress"  # canonical card kept


def test_prune_keeps_canonical_and_unrelated():
    s = _store()
    s.upsert_snapshot("18", Service.AIFACTORY, ServiceState(task_id="p:6", status="in_progress"))
    # canonical key matches -> nothing pruned
    assert s.prune_duplicate_stages(Service.AIFACTORY, {"p:6": "18"}) == 0
    assert s.get("18").aifactory.status == "in_progress"


def test_prune_only_clears_stage_when_other_services_present():
    s = _store()
    s.upsert_snapshot("af-6", Service.AIFACTORY, ServiceState(task_id="p:6", status="failed"))
    s.upsert_snapshot("af-6", Service.PFACTORY, ServiceState(task_id="pf:6", status="done"))
    s.upsert_snapshot("18", Service.AIFACTORY, ServiceState(task_id="p:6", status="in_progress"))
    assert s.prune_duplicate_stages(Service.AIFACTORY, {"p:6": "18"}) == 1
    row = s.get("af-6")
    assert row is not None and row.aifactory.status is None  # ai stage cleared
    assert row.pfactory.status == "done"  # row kept (pf remains)


def _repo(namespace, *, provider="github", instance="github.com", status="ok"):
    return RegistryRepository(
        id=namespace,
        provider=provider,
        instance=instance,
        namespace=namespace,
        default_branch=None,
        role="primary",
        primary=True,
        status=status,
    )


def _project(project_id, *repos, archived=False):
    return RegistryProject(
        id=project_id,
        slug="registry-live" if project_id == "live" else None,
        name=f"{project_id.title()} Project",
        team_id=None,
        archived=archived,
        repositories=repos,
    )


@pytest.fixture
def store(tmp_path):
    return CardStore(f"sqlite:///{tmp_path / 'reconcile.db'}")


def test_registry_refresh_creates_links_and_preserves_manual_and_archived_rows(store, monkeypatch):
    gh = store.create_connection(GitConnectionCreate(provider="github"))
    ghe = store.create_connection(
        GitConnectionCreate(provider="github", base_url="https://ghe.example.com:8443/api/v3")
    )
    linked = store.create_repository(gh.id, GitRepositoryCreate(project="acme/manual"))
    conflict = store.create_repository(
        gh.id, GitRepositoryCreate(project="acme/conflict", aifactory_project_id="hand")
    )
    archived = store.create_repository(
        gh.id, GitRepositoryCreate(project="acme/archived", aifactory_project_id="old")
    )
    other = store.scoped("another")
    other.create_connection(GitConnectionCreate(provider="github"))
    projects = [
        _project(
            "live",
            _repo("acme/new"),
            _repo("acme/manual"),
            _repo("acme/conflict"),
            _repo("acme/enterprise", instance="GHE.EXAMPLE.COM:8443"),
            _repo("acme/missing", instance="ghe.example.com"),
            _repo("acme/bad", status="conflict"),
            _repo("acme/unresolved", status="unresolved"),
        ),
        _project("old", _repo("acme/archived"), _repo("acme/archived-new"), archived=True),
        _project("remote-less"),
    ]
    settings = Settings(
        aifactory_registry="org:registry-key", aifactory_grants_url="https://registry.test"
    )
    monkeypatch.setattr(registry, "_snapshots", {})
    monkeypatch.setattr(routes_projects, "get_settings", lambda: settings)
    now = 100.0
    monkeypatch.setattr(registry, "monotonic", lambda: now)
    replies = {"org_id": "org", "projects": [p.model_dump(mode="json") for p in projects]}
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, json=replies))
    registry.registry_projects(
        settings, "default", reconcile=store.apply_registry, transport=transport
    )

    rows = {row.project: row for row in store.repositories()}
    assert set(rows) == {
        "acme/manual",
        "acme/new",
        "acme/conflict",
        "acme/enterprise",
        "acme/archived",
    }
    assert rows["acme/new"].connection_id == gh.id
    assert rows["acme/enterprise"].connection_id == ghe.id
    for path in ("acme/new", "acme/enterprise"):
        row = rows[path]
        assert (row.aifactory_project_id, row.import_enabled, row.source, row.is_default) == (
            "live",
            False,
            "registry",
            False,
        )
    assert (store.repository(linked.id).aifactory_project_id, rows["acme/manual"].source) == (
        "live",
        "manual",
    )
    assert rows["acme/manual"].import_enabled and rows["acme/manual"].is_default
    assert store.repository(conflict.id).aifactory_project_id == "hand"
    assert store.repository(archived.id).aifactory_project_id == "old"
    assert other.repositories() == []
    now += 60
    registry.registry_projects(
        settings, "default", reconcile=store.apply_registry, transport=transport
    )
    assert [(row.id, row.updated_at) for row in store.repositories()] == [
        (row.id, row.updated_at) for row in rows.values()
    ]

    app = create_app()
    app.dependency_overrides[cards_store_dep] = lambda: store
    client = TestClient(app)
    base = "/api/tenants/default/projects"
    listing = {p["id"]: p for p in client.get(base).json()}
    assert set(listing) == {"live", "hand", "old", "remote-less"}
    assert listing["hand"]["registry"] is False
    assert listing["old"]["archived"] is True
    assert listing["old"]["repository_ids"] == [archived.id]
    assert listing["remote-less"]["repositories"] == []
    assert listing["remote-less"]["connect_required"] is False
    live = listing["live"]
    assert live["registry"] is True and live["connect_required"] is True
    assert live["repositories"][0] == {
        "repository_id": rows["acme/new"].id,
        "path": "acme/new",
        "provider": "github",
        "primary": True,
    }
    assert {r["path"]: r["reason"] for r in live["repository_issues"]} == {
        "acme/conflict": "conflict",
        "acme/missing": "connect_required",
        "acme/bad": "conflict",
        "acme/unresolved": "unresolved",
    }
    assert client.get(base + "/resolve", params={"ref": "registry-live"}).json() == {
        "project": live
    }
    fallback = listing["remote-less"]
    assert fallback["slug"] == "remote-less-project"
    assert client.get(base + "/resolve", params={"ref": fallback["slug"]}).json() == {
        "project": fallback
    }


def test_ambiguous_authority_mounted_gitlab_and_non_gitlab_mount(store, monkeypatch):
    store.create_connection(GitConnectionCreate(provider="github"))
    store.create_connection(
        GitConnectionCreate(provider="github", base_url="https://api.github.com:443")
    )
    store.create_connection(
        GitConnectionCreate(provider="github", base_url="https://ghe.example.com/ghe-mount/api/v3")
    )
    gl_mounted = store.create_connection(
        GitConnectionCreate(
            provider="gitlab", base_url="https://gitlab.example.com:8443/mount/api/v4"
        )
    )
    snapshot = [
        _project(
            "live",
            _repo("acme/ambiguous"),
            _repo("ghe-mount/acme/widgets", provider="github", instance="ghe.example.com"),
            _repo("mount/acme/widgets", provider="gitlab", instance="gitlab.example.com:8443"),
            _repo("mountain/acme/widgets", provider="gitlab", instance="gitlab.example.com:8443"),
        ),
    ]
    store.apply_registry(snapshot)
    rows = store.repositories()
    assert len(rows) == 1
    assert rows[0].connection_id == gl_mounted.id
    assert rows[0].project == "acme/widgets"
    store.apply_registry(snapshot)
    assert len(store.repositories()) == 1
    monkeypatch.setattr(
        routes_projects,
        "get_settings",
        lambda: Settings(
            aifactory_registry="org:registry-key", aifactory_grants_url="https://registry.test"
        ),
    )
    monkeypatch.setattr(registry, "fetch_registry", lambda *_args, **_kwargs: tuple(snapshot))
    monkeypatch.setattr(registry, "_snapshots", {})
    app = create_app()
    app.dependency_overrides[cards_store_dep] = lambda: store
    (view,) = TestClient(app).get("/api/tenants/default/projects").json()
    assert view["connect_required"] is True
    assert {r["path"]: r["reason"] for r in view["repository_issues"]} == {
        "acme/ambiguous": "ambiguous",
        "ghe-mount/acme/widgets": "unsupported_mount_prefix",
        "mountain/acme/widgets": "connect_required",
    }
    assert view["repositories"] == [
        {
            "repository_id": rows[0].id,
            "path": "acme/widgets",
            "provider": "gitlab",
            "primary": True,
        }
    ]


def test_gitlab_mount_longest_match_ambiguity_and_case_folding(store, monkeypatch):
    store.create_connection(
        GitConnectionCreate(provider="gitlab", base_url="https://gitlab.example.com/a/api/v4")
    )
    nested = store.create_connection(
        GitConnectionCreate(provider="gitlab", base_url="https://gitlab.example.com/a/b/api/v4")
    )
    store.create_connection(
        GitConnectionCreate(provider="gitlab", base_url="https://gitlab.other.com/same/api/v4")
    )
    store.create_connection(
        GitConnectionCreate(provider="gitlab", base_url="https://gitlab.other.com/same")
    )
    cased = store.create_connection(
        GitConnectionCreate(provider="gitlab", base_url="https://gitlab.case.com/Mount/api/v4")
    )
    snapshot = [
        _project(
            "p1",
            _repo("a/b/x/r", provider="gitlab", instance="gitlab.example.com"),
            _repo("same/x/r", provider="gitlab", instance="gitlab.other.com"),
            _repo("mount/acme/w", provider="gitlab", instance="gitlab.case.com"),
        )
    ]
    store.apply_registry(snapshot)
    by_conn = {r.connection_id: r for r in store.repositories()}
    assert set(by_conn) == {nested.id, cased.id}
    assert by_conn[nested.id].project == "x/r"
    assert by_conn[cased.id].project == "acme/w"

    monkeypatch.setattr(
        routes_projects,
        "get_settings",
        lambda: Settings(
            aifactory_registry="org:registry-key", aifactory_grants_url="https://registry.test"
        ),
    )
    monkeypatch.setattr(registry, "fetch_registry", lambda *_args, **_kwargs: tuple(snapshot))
    monkeypatch.setattr(registry, "_snapshots", {})
    app = create_app()
    app.dependency_overrides[cards_store_dep] = lambda: store
    (view,) = TestClient(app).get("/api/tenants/default/projects").json()
    assert {r["path"]: r["reason"] for r in view["repository_issues"]} == {
        "same/x/r": "ambiguous",
    }


def test_unbound_catalog_keeps_legacy_shape(store):
    gh = store.create_connection(GitConnectionCreate(provider="github"))
    row = store.create_repository(
        gh.id, GitRepositoryCreate(project="acme/widgets", aifactory_project_id="p")
    )
    app = create_app()
    app.dependency_overrides[cards_store_dep] = lambda: store
    assert TestClient(app).get("/api/tenants/default/projects").json() == [
        {
            "id": "p",
            "slug": "widgets",
            "name": "widgets",
            "created_at": row.created_at.isoformat(),
            "repository_ids": [row.id],
            "repo_paths": ["acme/widgets"],
        }
    ]


@pytest.mark.parametrize("preexisting_duplicate", [False, True])
def test_registry_matches_repository_paths_case_insensitively(
    store, monkeypatch, preexisting_duplicate
):
    gh = store.create_connection(GitConnectionCreate(provider="github"))
    manual = store.create_repository(gh.id, GitRepositoryCreate(project="Org/Repo"))
    if preexisting_duplicate:
        store.create_repository(gh.id, GitRepositoryCreate(project="org/repo"))
    snapshot = (_project("live", _repo("org/repo")),)
    settings = Settings(
        aifactory_registry="org:registry-key", aifactory_grants_url="https://registry.test"
    )
    monkeypatch.setattr(registry, "_snapshots", {})
    monkeypatch.setattr(registry, "fetch_registry", lambda *_args, **_kwargs: snapshot)

    views = {project["id"]: project for project in list_projects(store, settings=settings)}
    if preexisting_duplicate:
        assert len(store.repositories()) == 2
        assert all(row.aifactory_project_id is None for row in store.repositories())
        assert views["live"]["repository_issues"][0]["reason"] == "ambiguous"
    else:
        (row,) = store.repositories()
        assert (row.id, row.project, row.source, row.aifactory_project_id) == (
            manual.id,
            "Org/Repo",
            "manual",
            "live",
        )
        assert views["live"]["repositories"][0]["path"] == "Org/Repo"
        assert views["live"]["repository_ids"] == [manual.id]


def test_registry_repository_stays_listed_when_its_project_leaves_the_snapshot(store, monkeypatch):
    store.create_connection(GitConnectionCreate(provider="github"))
    store.apply_registry([_project("removed", _repo("acme/still-tracked"))])
    (repo,) = store.repositories()
    assert repo.source == "registry"
    settings = Settings(
        aifactory_registry="org:registry-key", aifactory_grants_url="https://registry.test"
    )
    monkeypatch.setattr(registry, "_snapshots", {})
    monkeypatch.setattr(registry, "fetch_registry", lambda *_args, **_kwargs: (_project("live"),))

    listing = {project["id"]: project for project in list_projects(store, settings=settings)}
    assert listing["live"]["registry"] is True
    removed = listing["removed"]
    assert removed["registry"] is False
    assert removed["repository_ids"] == [repo.id]
    assert resolve_project(store, removed["slug"], settings=settings) == {"project": removed}
    assert store.repository(repo.id).source == "registry"


def _viewer_sees(project_id, linked_to):
    access = CardAccess(mode="grants", roles={project_id: "viewer"})
    return access.project_visible(linked_to)


def test_registry_repository_that_leaves_an_active_project_is_unlinked(store):
    store.create_connection(GitConnectionCreate(provider="github"))
    store.apply_registry([_project("p", _repo("acme/a"), _repo("acme/b"))])
    store.apply_registry([_project("p", _repo("acme/a"))])
    rows = {r.project: r for r in store.repositories()}
    assert rows["acme/b"].source == "registry"
    assert rows["acme/b"].aifactory_project_id is None
    assert not _viewer_sees("p", rows["acme/b"].aifactory_project_id)
    assert rows["acme/a"].aifactory_project_id == "p"


def test_registry_repository_moved_to_another_project_is_relinked(store):
    store.create_connection(GitConnectionCreate(provider="github"))
    store.apply_registry([_project("p", _repo("acme/a"))])
    (first,) = store.repositories()
    store.apply_registry([_project("p"), _project("q", _repo("acme/a"))])
    (moved,) = store.repositories()
    assert moved.id == first.id
    assert moved.aifactory_project_id == "q"
    assert _viewer_sees("q", moved.aifactory_project_id)
    assert not _viewer_sees("p", moved.aifactory_project_id)


def test_manual_and_archived_project_rows_keep_their_link(store):
    gh = store.create_connection(GitConnectionCreate(provider="github"))
    store.create_repository(
        gh.id, GitRepositoryCreate(project="acme/manual", aifactory_project_id="p")
    )
    store.apply_registry([_project("old", _repo("acme/reg"))])
    store.apply_registry([_project("p"), _project("old", archived=True)])
    rows = {r.project: r for r in store.repositories()}
    assert rows["acme/manual"].aifactory_project_id == "p"
    assert rows["acme/reg"].aifactory_project_id == "old"


def test_listed_repository_that_does_not_match_now_is_unlinked_then_relinked(store):
    store.create_connection(GitConnectionCreate(provider="github"))
    store.apply_registry([_project("p", _repo("acme/a"))])
    store.apply_registry([_project("p", _repo("acme/a", status="conflict"))])
    (row,) = store.repositories()
    assert row.aifactory_project_id is None
    store.apply_registry([_project("p", _repo("acme/a"))])
    (row,) = store.repositories()
    assert row.aifactory_project_id == "p"


def test_admin_repoint_of_a_registry_row_survives_refresh(store):
    store.create_connection(GitConnectionCreate(provider="github"))
    store.apply_registry([_project("p", _repo("acme/a")), _project("q")])
    (row,) = store.repositories()
    store.update_repository(row.id, GitRepositoryUpdate(aifactory_project_id="q"))
    store.apply_registry([_project("p", _repo("acme/a")), _project("q")])
    (row,) = store.repositories()
    assert (row.source, row.aifactory_project_id) == ("manual", "q")
