"""The portal's project rules, exposed through tenant-bound read surfaces."""

from __future__ import annotations

import json
from datetime import datetime
from math import trunc
from pathlib import Path

import pytest
from cfactory import api_deps, auth, mcp, projects, registry, routes_git_config
from cfactory.access import CardAccess
from cfactory.app import create_app
from cfactory.audit import AuditStore
from cfactory.auth import READ
from cfactory.cards import CardStore
from cfactory.config import Settings
from cfactory.git_connections import GitConnectionCreate, GitRepositoryCreate
from fastapi.testclient import TestClient

FIXTURE = json.loads((Path(__file__).parent / "data/projects.json").read_text())


def test_project_rules() -> None:
    derived = projects.derive_projects(FIXTURE["repositories"])
    assert derived == [
        {key: value for key, value in project.items() if key != "server_canonical"}
        for project in FIXTURE["expected_projects"]
    ]
    all_projects = derived + FIXTURE["extra_projects"]
    assert projects.project_slugs(all_projects) == FIXTURE["expected_slugs"]
    for case in FIXTURE["references"]:
        found = projects.find_project(all_projects, case["ref"])
        assert (found["id"] if found else None) == case["id"]
    assert projects.find_project(derived, "demo") is None
    assert projects.slugify("Café / Widgets", "fallback") == "cafe-widgets"
    assert projects.slugify("---", "fallback") == "fallback"
    assert projects._created(FIXTURE["extra_projects"][1]) == projects._created(
        FIXTURE["extra_projects"][2]
    )
    assert projects._created(FIXTURE["extra_projects"][3]) == projects._created(
        FIXTURE["extra_projects"][4]
    )
    missing_slug = {"id": "x", "name": "X", "repo_paths": [], "created_at": "", "slug": None}
    assert projects.matching_projects([missing_slug], "") == []
    assert projects.find_project([missing_slug], "missing") is None
    assert (
        projects.matching_projects(
            [{"id": "x", "name": "X", "repo_paths": [], "created_at": ""}], ""
        )
        == []
    )


def test_date_only_is_utc_but_naive_datetime_is_local() -> None:
    # JS: new Date("YYYY-MM-DD") is UTC; a datetime without an offset is local time.
    # Compared against this process's own local time, so other tests' TZ state can't break it.
    day = projects._created({"created_at": "2026-05-01"})
    assert day == projects._created({"created_at": "2026-05-01T00:00:00Z"})
    local = trunc(datetime(2026, 5, 1).timestamp() * 1000)  # noqa: DTZ001 - naive on purpose
    assert projects._created({"created_at": "2026-05-01T00:00:00"}) == local


def test_rest_and_mcp_are_read_scoped_and_tenant_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cards = CardStore(f"sqlite:///{tmp_path / 'cards.db'}")
    acme = cards.scoped("acme")
    other_store = cards.scoped("other")
    acme_connection = acme.create_connection(GitConnectionCreate())
    other_connection = other_store.create_connection(GitConnectionCreate())
    for path in ("acme/widgets", "acme/other"):
        acme.create_repository(
            acme_connection.id,
            GitRepositoryCreate(project=path, aifactory_project_id="acme-project"),
        )
    other_store.create_repository(other_connection.id, GitRepositoryCreate(project="other/private"))
    settings = Settings(multi_tenant=True)
    keystore = auth.KeyStore({"reader-key": {READ}, "writer-key": {"write"}})
    monkeypatch.setattr(api_deps, "get_settings", lambda: settings)
    monkeypatch.setattr(api_deps, "get_cards_store", lambda: cards)
    monkeypatch.setattr(routes_git_config, "get_settings", lambda: settings)
    monkeypatch.setattr(mcp, "get_settings", lambda: settings)
    monkeypatch.setattr(mcp, "get_keystore", lambda: keystore)
    monkeypatch.setattr(
        mcp, "cards_store_dep", lambda tenant=None: cards.scoped(tenant or "default")
    )
    monkeypatch.setattr(
        mcp,
        "get_audit_store",
        lambda: AuditStore(f"sqlite:///{tmp_path / 'audit.db'}", hmac_secret="test"),  # noqa: S106 - test-only HMAC key
    )
    app = create_app()
    app.dependency_overrides[auth.keystore_dep] = lambda: keystore
    client = TestClient(app)
    headers = {"X-Tenant-Id": "acme", "Authorization": "Bearer reader-key"}
    url = "/api/tenants/acme/projects"
    listed = client.get(url, headers=headers)
    assert listed.status_code == 200
    assert listed.json() == [
        {
            "id": "acme-project",
            "name": "widgets",
            "slug": "widgets",
            "created_at": listed.json()[0]["created_at"],
            "repository_ids": [1, 2],
            "repo_paths": ["acme/other", "acme/widgets"],
        }
    ]
    assert client.get(f"{url}/resolve", params={"ref": "missing"}, headers=headers).json() == {
        "error": "unknown"
    }
    assert (
        client.get(f"{url}/resolve", params={"ref": "widgets"}, headers=headers).json()["project"][
            "id"
        ]
        == "acme-project"
    )
    assert client.get(url, headers={**headers, "X-Tenant-Id": "other"}).status_code == 403
    other_headers = {**headers, "X-Tenant-Id": "other"}
    other_projects = client.get("/api/tenants/other/projects", headers=other_headers).json()
    assert len(other_projects) == 1
    assert other_projects[0]["repo_paths"] == ["other/private"]
    assert other_projects[0]["id"] != "acme-project"
    assert (
        client.get(url, headers={**headers, "Authorization": "Bearer writer-key"}).status_code
        == 403
    )

    assert mcp.TOOL_SCOPES["cfactory_list_projects"] == READ
    assert mcp.TOOL_SCOPES["cfactory_resolve_project"] == READ
    for name, args, expected in (
        ("cfactory_list_projects", {}, listed.json()),
        ("cfactory_resolve_project", {"ref": "widgets"}, {"project": listed.json()[0]}),
    ):
        response = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": args},
            },
        )
        assert response.status_code == 200
        result = response.json()["result"]
        assert result.get("isError") is not True
        assert json.loads(result["content"][0]["text"]) == expected
    other = client.post(
        "/mcp",
        headers=other_headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "cfactory_list_projects", "arguments": {}},
        },
    )
    assert json.loads(other.json()["result"]["content"][0]["text"]) == other_projects
    denied = client.post(
        "/mcp",
        headers={**headers, "Authorization": "Bearer writer-key"},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "cfactory_list_projects", "arguments": {}},
        },
    )
    assert denied.status_code == 403
    assert "read" in denied.json()["detail"]


def test_hidden_projects_do_not_shape_visible_names(tmp_path: Path) -> None:
    cards = CardStore(f"sqlite:///{tmp_path / 'cards.db'}")
    store = cards.scoped("acme")
    conn = store.create_connection(GitConnectionCreate())
    store.create_repository(
        conn.id, GitRepositoryCreate(project="acme/widgets", aifactory_project_id="p-vis")
    )
    store.create_repository(
        conn.id, GitRepositoryCreate(project="other/widgets", aifactory_project_id="p-hid")
    )

    access = CardAccess(mode="grants", roles={"p-vis": "viewer"})
    visible = projects.list_projects(store, access)
    assert len(visible) == 1
    assert visible[0]["id"] == "p-vis"
    assert visible[0]["name"] == "widgets"
    assert visible[0]["slug"] == "widgets"
    own_id_slug = f"widgets-{projects.slugify('p-vis', 'project')[:8]}"
    assert projects.resolve_project(store, own_id_slug, access) == {"project": visible[0]}

    admin_list = projects.list_projects(store, CardAccess(mode="grants", org_admin=True))
    assert admin_list == projects.list_projects(store)


def test_hidden_registry_slug_is_not_reserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cards = CardStore(f"sqlite:///{tmp_path / 'cards.db'}")
    store = cards.scoped("default")
    conn = store.create_connection(GitConnectionCreate())
    store.create_repository(
        conn.id, GitRepositoryCreate(project="acme/widgets", aifactory_project_id="p-vis")
    )
    settings = Settings(
        aifactory_grants="org-one:grants-sentinel-secret",
        aifactory_grants_url="https://grants.test",
        aifactory_registry="org-one:registry-key",
    )
    monkeypatch.setattr(registry, "_snapshots", {})
    own_id_slug = f"widgets-{projects.slugify('p-vis', 'project')[:8]}"
    # Two hidden slugs take the visible project's bare and id forms, so the admin
    # listing gives it a counter slug that only the hidden collision explains.
    snapshot = tuple(
        registry.RegistryProject(
            id=project_id,
            slug=slug,
            name="widgets",
            team_id=None,
            archived=False,
            repositories=(),
        )
        for project_id, slug in (("p-hid", "widgets"), ("p-hid2", own_id_slug))
    )
    monkeypatch.setattr(registry, "fetch_registry", lambda *_args, **_kwargs: snapshot)

    viewer_projects = projects.list_projects(
        store, CardAccess(mode="grants", roles={"p-vis": "viewer"}), settings=settings
    )
    assert len(viewer_projects) == 1
    assert viewer_projects[0]["id"] == "p-vis"
    assert viewer_projects[0]["slug"] == "widgets"

    admin_projects = projects.list_projects(
        store, CardAccess(mode="grants", org_admin=True), settings=settings
    )
    manual_for_admin = next(p for p in admin_projects if p["id"] == "p-vis")
    assert manual_for_admin["slug"] == f"{own_id_slug}-2"

    # The narrowed promise: the viewer's own forms resolve, the collision-only one does not.
    viewer = CardAccess(mode="grants", roles={"p-vis": "viewer"})
    for ref in ("widgets", own_id_slug, "p-vis"):
        assert projects.resolve_project(store, ref, viewer, settings=settings) == {
            "project": viewer_projects[0]
        }
    assert projects.resolve_project(store, f"{own_id_slug}-2", viewer, settings=settings) == {
        "error": "unknown"
    }


def test_synthetic_repo_id_link_shows_only_linked_row(tmp_path: Path) -> None:
    cards = CardStore(f"sqlite:///{tmp_path / 'cards.db'}")
    store = cards.scoped("acme")
    conn = store.create_connection(GitConnectionCreate())
    row_a = store.create_repository(conn.id, GitRepositoryCreate(project="other/unlinked"))
    synthetic_id = f"repo:{row_a.id}"
    row_b = store.create_repository(
        conn.id, GitRepositoryCreate(project="acme/linked", aifactory_project_id=synthetic_id)
    )

    visible = projects.list_projects(
        store, CardAccess(mode="grants", roles={synthetic_id: "viewer"})
    )
    assert len(visible) == 1
    assert visible[0]["id"] == synthetic_id
    assert visible[0]["repository_ids"] == [row_b.id]
