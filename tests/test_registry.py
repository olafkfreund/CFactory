"""AIFactory registry transport, validation, cache, and lifespan coverage."""

from functools import partial
from threading import Event

import httpx
import pytest
from cfactory import app, cards as cards_module, config, db, registry, routes_services
from cfactory.config import Settings
from fastapi.testclient import TestClient

_KEY = "registry-test-key"
_URL = "https://registry.test"


@pytest.fixture
def settings(monkeypatch, tmp_path):
    monkeypatch.setenv("CFACTORY_AIFACTORY_REGISTRY", f"default=org-1:{_KEY},beta=org-2:other")
    monkeypatch.setenv("CFACTORY_AIFACTORY_GRANTS_URL", _URL)
    monkeypatch.setattr(registry, "_snapshots", {})
    return Settings(
        workspace_root=str(tmp_path),
        database_url=f"sqlite:///{tmp_path / 'cfactory.db'}",
        aifactory_api_url="https://tasks.test",
        subscribe_upstreams=False,
        live_progress=False,
        import_poll=False,
    )


@pytest.fixture
def payload():
    repositories = [
        {
            "id": f"repository-{status}",
            "provider": "unresolved" if status == "unresolved" else "github",
            "instance": "git.example.com" if status == "unresolved" else "github.com",
            "namespace": f"acme/{status}",
            "default_branch": None if status == "unresolved" else "main",
            "role": "primary" if status == "ok" else "service",
            "primary": status == "ok",
            "status": status,
        }
        for status in ("ok", "conflict", "unresolved")
    ]
    return {
        "org_id": "org-1",
        "projects": [
            {
                "id": "project-1",
                "slug": "widgets",
                "name": "Widgets",
                "team_id": "team-1",
                "archived": False,
                "repositories": repositories,
            },
            {
                "id": "project-2",
                "slug": None,
                "name": "Archived project",
                "team_id": None,
                "archived": True,
                "repositories": [],
            },
        ],
    }


def test_registry_parses_snapshot(settings, payload):
    def respond(request):
        assert request.method == "GET"
        assert str(request.url) == f"{_URL}/api/orgs/org-1/registry?include_archived=true"
        assert request.headers["Authorization"] == f"Bearer {_KEY}"
        assert request.extensions["timeout"]["read"] == 5.0
        return httpx.Response(200, json=payload)

    projects = registry.registry_projects(
        settings, "default", transport=httpx.MockTransport(respond)
    )
    active, archived = projects
    assert [repo.status for repo in active.repositories] == ["ok", "conflict", "unresolved"]
    assert active.repositories[2].default_branch is None
    assert archived.archived and archived.slug is None and archived.team_id is None
    assert not archived.repositories


@pytest.mark.parametrize("invalid", ["extra", "org", "type"])
def test_registry_rejects_invalid_snapshot(settings, payload, invalid, caplog):
    repo = payload["projects"][0]["repositories"][0]
    if invalid == "extra":
        repo["unexpected"] = _KEY
    elif invalid == "org":
        payload["org_id"] = "another-org"
    else:
        repo["primary"] = "true"
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, json=payload))

    assert registry.registry_projects(settings, "default", transport=transport) == []
    assert "AIFactory registry lookup failed" in caplog.text
    assert _KEY not in caplog.text


def test_refresh_keeps_last_good_snapshot_and_never_follows_redirects(
    settings, payload, caplog, monkeypatch
):
    now = 100.0
    monkeypatch.setattr(registry, "monotonic", lambda: now)
    visits = []

    def respond(request):
        visits.append(request.url.host)
        if len(visits) == 2:
            return httpx.Response(307, headers={"Location": "https://replacement.test/registry"})
        if len(visits) == 3:
            raise httpx.ConnectError(f"connection failed with {_KEY}", request=request)
        return httpx.Response(200, json=payload)

    transport = httpx.MockTransport(respond)
    projects = registry.registry_projects(settings, "default", transport=transport)
    assert projects and not registry._snapshots["default"].stale
    now += 59
    assert registry.registry_projects(settings, "default", transport=transport) == projects
    assert visits == ["registry.test"]

    for elapsed in (1, 60):
        now += elapsed
        assert registry.registry_projects(settings, "default", transport=transport) == projects
        assert registry._snapshots["default"].stale

    now += 60
    payload["projects"].clear()
    assert registry.registry_projects(settings, "default", transport=transport) == []
    assert not registry._snapshots["default"].stale
    assert visits == ["registry.test"] * 4
    assert _KEY not in caplog.text
    assert _KEY not in repr(settings)
    assert _KEY not in repr(settings.registry_binding("default"))


def test_registry_config_validation(monkeypatch, tmp_path):
    monkeypatch.delenv("CFACTORY_AIFACTORY_GRANTS_URL", raising=False)
    monkeypatch.setenv("CFACTORY_AIFACTORY_REGISTRY", f"default=org-1:{_KEY}")
    with pytest.raises(RuntimeError, match="CFACTORY_AIFACTORY_GRANTS_URL"):
        Settings()
    monkeypatch.setenv("CFACTORY_AIFACTORY_REGISTRY", f"default=org-1:{_KEY},default=malformed")
    with pytest.raises(RuntimeError, match="Invalid CFACTORY_AIFACTORY_REGISTRY") as error:
        Settings()
    assert _KEY not in str(error.value)

    monkeypatch.delenv("CFACTORY_AIFACTORY_REGISTRY")
    dotenv = tmp_path / ".env"
    dotenv.write_text(f"CFACTORY_AIFACTORY_REGISTRY=default=org-1:{_KEY}\n")
    (tmp_path / "CFACTORY_AIFACTORY_REGISTRY").write_text(f"default=org-1:{_KEY}")
    assert not Settings(_env_file=dotenv, _secrets_dir=tmp_path).registry_tenants


def test_services_edit_leaves_registry_url_fixed(settings, payload, monkeypatch):
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    monkeypatch.setattr(routes_services, "get_settings", lambda: settings)
    monkeypatch.setattr(routes_services, "build_adapters", list)
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json=payload)

    client = TestClient(app.create_app())
    response = client.put("/api/services/aifactory", json={"url": "https://replacement.test"})
    assert response.status_code == 200, response.text
    assert settings.aifactory_api_url == "https://replacement.test"
    assert registry.fetch_registry(settings, "default", transport=httpx.MockTransport(respond))
    assert [request.url.host for request in requests] == ["registry.test"]
    assert requests[0].headers["Authorization"] == f"Bearer {_KEY}"


def test_lifespan_refreshes_all_bound_tenants(settings, monkeypatch, payload):
    monkeypatch.setattr(app, "get_settings", lambda: settings)
    monkeypatch.setattr(db, "get_settings", lambda: settings)
    monkeypatch.setattr(cards_module, "_cards_store", None)
    seen = {"org-1": Event(), "org-2": Event()}

    def respond(request):
        org_id = request.url.path.split("/")[-2]
        seen[org_id].set()
        return httpx.Response(200, json={**payload, "org_id": org_id})

    monkeypatch.setattr(
        registry,
        "registry_projects",
        partial(registry.registry_projects, transport=httpx.MockTransport(respond)),
    )
    with TestClient(app.create_app()):
        assert all(event.wait(5) for event in seen.values())
