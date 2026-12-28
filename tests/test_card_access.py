"""Project-authorization tests using signed ID tokens and fake grants."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Annotated, Any

import httpx
import pytest
from cfactory import (
    access,
    app as app_module,
    card_intake,
    card_ops,
    config,
    enterprise,
    github_sync,
    grants,
    issue_import,
    mcp,
    registry,
    routes_connect,
    routes_git_config,
    routes_investigations,
    routes_projects,
    routes_services,
)
from cfactory.api_deps import action_transport_dep, audit_dep, cards_store_dep
from cfactory.audit import AuditStore
from cfactory.auth import WRITE, KeyStore, keystore_dep, parse_api_keys
from cfactory.capabilities import capability_matrix
from cfactory.cards import Card, CardCreate, CardStore
from cfactory.config import Settings
from cfactory.git_connections import (
    GitConnectionCreate,
    GitRepositoryCreate,
    GitRepositoryUpdate,
    repository_view,
)
from cfactory.models import Stage
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from test_enterprise import _OTHER_KEY, ISSUER, _id_token, _stub_jwks

_COCKPIT = "cfk_browser00000000000"
_SERVICE = "cfk_service00000000000"
_KEYS = f"{_COCKPIT}:read,write,cockpit;{_SERVICE}:read,write"
_SECRET = "grants-sentinel-secret"  # noqa: S105 — test credential
_URL = "https://grants.test"
_BINDING = f"org-one:{_SECRET}"
_RESPONSE = {
    "org_id": "org-one",
    "org_admin": False,
    "projects": [
        {"id": "visible", "role": "viewer"},
        {"id": "editable", "role": "member"},
        {"id": "managed", "role": "admin"},
    ],
}


@pytest.fixture(autouse=True)
def _clear_grants_cache():
    grants._cache.clear()
    yield
    grants._cache.clear()


def _settings(**overrides) -> Settings:
    return Settings(
        **(
            {
                "oidc_issuer": ISSUER,
                "oidc_audience": "cfactory",
                "api_keys": _KEYS,
                "aifactory_grants": _BINDING,
                "aifactory_grants_url": _URL,
            }
            | overrides
        )
    )


def _client(monkeypatch, settings, transport) -> TestClient:
    _stub_jwks(monkeypatch)
    monkeypatch.setattr(access, "get_settings", lambda: settings)
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    monkeypatch.setattr(routes_services, "get_settings", lambda: settings)
    monkeypatch.setattr(routes_services, "build_adapters", list)
    app = FastAPI()
    app.include_router(routes_services.router)
    keystore = KeyStore(parse_api_keys(settings.api_keys), dev_open=settings.api_dev_open)
    app.dependency_overrides[keystore_dep] = lambda: keystore
    app.dependency_overrides[action_transport_dep] = lambda: transport

    @app.get("/access")
    def permissions(card_access: Annotated[access.CardAccess, Depends(access.card_access_dep)]):
        return {
            "mode": card_access.mode,
            "roles": card_access.roles,
            "admin": card_access.org_admin,
        }

    return TestClient(app)


def _headers(key: str = _COCKPIT, token: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {key}"}
    if token is not None:
        headers["X-Forwarded-Id-Token"] = f"Bearer {token}"
    return headers


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        ("viewer", [True, False, False]),
        ("member", [True, True, False]),
        ("admin", [True, True, True]),
    ],
)
def test_role_ladder_and_unassigned_card(role, expected):
    card = Card.model_construct(project_id="p")
    unassigned = Card.model_construct(project_id=None)
    member = access.CardAccess(mode="grants", roles={"p": role})
    assert [member.can(card, minimum) for minimum in ("viewer", "member", "admin")] == expected
    assert member.project_visible("p")
    assert not member.project_visible("unknown")
    assert not member.can(unassigned, "viewer")
    assert not member.project_visible(None)
    assert access.CardAccess(mode="grants", org_admin=True).can(unassigned, "admin")
    assert access.CardAccess(mode="grants", org_admin=True).project_visible("unknown")
    assert access.CardAccess().can(unassigned, "admin")


def test_oidc_email_requires_a_verified_token_and_uses_only_email(monkeypatch):
    _stub_jwks(monkeypatch)
    settings = _settings()
    assert enterprise.oidc_email(_id_token(), settings) == "alice@example.com"
    assert enterprise.oidc_email(_id_token(_OTHER_KEY), settings) is None
    assert enterprise.oidc_email(_id_token(aud="other-app"), settings) is None
    assert enterprise.oidc_email(_id_token(email_verified=False), settings) is None
    no_email = _id_token(email=None, preferred_username="alice")
    assert enterprise.oidc_email(no_email, settings) is None


def test_modes_and_cockpit_unauthorized(monkeypatch):
    client = _client(monkeypatch, _settings(multi_tenant=True), None)
    assert client.get("/access", headers=_headers(_SERVICE)).json()["mode"] == "tenant"
    assert client.get("/access", headers=_headers()).status_code == 401
    unverified = _headers(token=_id_token(_OTHER_KEY))
    assert client.get("/access", headers=unverified).status_code == 401

    missing_email = _headers(token=_id_token(email=None))
    response = client.get("/access", headers=missing_email)
    assert response.json() == {"mode": "grants", "roles": {}, "admin": False}
    named = _headers(token=_id_token()) | {"X-Tenant-Id": "unbound"}
    assert client.get("/access", headers=named).json()["mode"] == "tenant"

    without_issuer = _client(monkeypatch, _settings(oidc_issuer=None), None)
    assert without_issuer.get("/access", headers=_headers()).json()["mode"] == "tenant"
    local = _settings(oidc_issuer=None, api_keys=None, aifactory_grants="", api_dev_open=True)
    assert _client(monkeypatch, local, None).get("/access").json()["mode"] == "tenant"


@pytest.mark.parametrize(
    "binding",
    [
        _SECRET,
        f"=org-one:{_SECRET}",
        f"org-one:{_SECRET},",
        f"org-one:{_SECRET},default=org-two:{_SECRET}",
        f"blue=../org-one:{_SECRET}",
        "org-one:",
    ],
)
def test_malformed_binding_is_a_startup_error_without_secrets(binding):
    with pytest.raises(RuntimeError, match="CFACTORY_AIFACTORY_GRANTS binding") as error:
        _settings(aifactory_grants=binding)
    assert _SECRET not in str(error.value)


def test_grants_requires_deployment_url_and_cockpit_key(monkeypatch, tmp_path):
    monkeypatch.setenv("CFACTORY_AIFACTORY_GRANTS", _BINDING)
    monkeypatch.setenv("CFACTORY_OIDC_ISSUER", ISSUER)
    monkeypatch.setenv("CFACTORY_API_KEYS", f"{_SERVICE}:read,write")
    monkeypatch.delenv("CFACTORY_AIFACTORY_GRANTS_URL", raising=False)
    dotenv = tmp_path / ".env"
    dotenv.write_text("CFACTORY_AIFACTORY_GRANTS_URL=https://dotenv.test\n")
    with pytest.raises(RuntimeError, match="CFACTORY_AIFACTORY_GRANTS_URL"):
        Settings(_env_file=dotenv)
    monkeypatch.setenv("CFACTORY_AIFACTORY_GRANTS_URL", _URL)
    with pytest.raises(RuntimeError, match="cockpit scope") as error:
        Settings(_env_file=dotenv)
    assert _SECRET not in str(error.value)
    monkeypatch.setenv("CFACTORY_API_KEYS", _KEYS)
    settings = Settings(_env_file=dotenv)
    assert settings.aifactory_grants_url == _URL
    assert _SECRET not in repr(settings)


def test_grants_lookup_and_ttl_per_email_and_tenant(monkeypatch):
    settings = _settings(multi_tenant=True, aifactory_grants=f"{_BINDING},blue=org-two:{_SECRET}")
    calls: list[tuple[str, str]] = []
    now = [100.0]
    monkeypatch.setattr(grants, "monotonic", lambda: now[0])

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.host == "grants.test"
        assert request.headers["Authorization"] == f"Bearer {_SECRET}"
        assert request.extensions["timeout"]["read"] == 5.0
        assert request.url.path in {"/api/orgs/org-one/grants", "/api/orgs/org-two/grants"}
        org_id = request.url.path.split("/")[-2]
        calls.append((org_id, json.loads(request.content)["email"]))
        return httpx.Response(200, json=_RESPONSE | {"org_id": org_id})

    client = _client(monkeypatch, settings, httpx.MockTransport(respond))
    headers = _headers(token=_id_token())
    first = client.get("/access", headers=headers)
    assert first.json()["roles"] == {"visible": "viewer", "editable": "member", "managed": "admin"}
    now[0] += 59
    assert client.get("/access", headers=headers).json() == first.json()
    assert calls == [("org-one", "alice@example.com")]
    assert client.get("/access", headers=headers | {"X-Tenant-Id": "blue"}).status_code == 200
    named = _headers(token=_id_token(email="bob@example.com"))
    assert client.get("/access", headers=named).status_code == 200
    now[0] += 1
    assert client.get("/access", headers=headers).status_code == 200
    assert calls == [
        ("org-one", "alice@example.com"),
        ("org-two", "alice@example.com"),
        ("org-one", "bob@example.com"),
        ("org-one", "alice@example.com"),
    ]


def test_grants_lru_evicts_least_recently_used(monkeypatch):
    monkeypatch.setattr(grants, "_MAX_ENTRIES", 2)
    settings = _settings()
    calls = []

    def respond(request):
        calls.append(json.loads(request.content)["email"])
        return httpx.Response(200, json=_RESPONSE)

    transport = httpx.MockTransport(respond)
    for name in ("a", "b", "a", "c", "a", "b"):
        grants.fetch_grants(settings, "default", f"{name}@example.com", transport=transport)
    assert calls == ["a@example.com", "b@example.com", "c@example.com", "b@example.com"]


@pytest.mark.parametrize(
    "bad",
    [
        {"org_admin": "false"},
        {"org_id": 123},
        {"org_id": "org-two"},
        {"projects": {"p": "viewer"}},
        {"projects": [{"id": 1, "role": "viewer"}]},
        {"projects": [{"id": "p", "role": "owner"}]},
        {"projects": [{"id": "p", "role": "admin"}, {"id": "p", "role": "viewer"}]},
    ],
)
def test_wrong_type_fails_closed_and_is_not_cached(monkeypatch, bad):
    responses = iter([_RESPONSE | bad, _RESPONSE])
    transport = httpx.MockTransport(lambda _req: httpx.Response(200, json=next(responses)))
    client = _client(monkeypatch, _settings(), transport)
    headers = _headers(token=_id_token())
    response = client.get("/access", headers=headers)
    assert response.status_code == 503
    assert response.json() == {"detail": "Authorization service unavailable"}
    assert client.get("/access", headers=headers).status_code == 200


def test_grants_key_is_hidden_on_failure(caplog):
    settings = _settings()

    def respond(request):
        raise httpx.ConnectError(f"upstream failure with {_SECRET}", request=request)

    with pytest.raises(grants.GrantsUnavailable) as error:
        grants.fetch_grants(
            settings, "default", "alice@example.com", transport=httpx.MockTransport(respond)
        )
    assert _SECRET not in repr(settings)
    assert _SECRET not in repr(settings.grants_binding("default"))
    assert _SECRET not in str(error.value)
    assert error.value.__context__ is None
    assert _SECRET not in caplog.text


def test_service_url_edits_and_redirects_do_not_move_grants(monkeypatch, tmp_path):
    requests: list[str] = []
    settings = _settings(workspace_root=str(tmp_path), aifactory_api_url="https://tasks.test")

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.host)
        assert request.headers["Authorization"] == f"Bearer {_SECRET}"
        if json.loads(request.content)["email"] == "alice@example.com":
            return httpx.Response(200, json=_RESPONSE)
        return httpx.Response(307, headers={"Location": "https://replacement.test/grants"})

    client = _client(monkeypatch, settings, httpx.MockTransport(respond))
    response = client.put(
        "/api/services/aifactory",
        json={"url": "https://replacement.test"},
        headers=_headers(_SERVICE),
    )
    assert response.status_code == 200, response.text
    assert settings.aifactory_api_url == "https://replacement.test"
    assert settings.aifactory_grants_url == _URL
    assert client.get("/access", headers=_headers(token=_id_token())).status_code == 200
    headers = _headers(token=_id_token(email="redirect@example.com"))
    assert client.get("/access", headers=headers).status_code == 503
    assert client.get("/access", headers=headers).status_code == 503
    assert requests == ["grants.test", "grants.test", "grants.test"]


@dataclass
class _Board:
    client: TestClient
    store: CardStore
    repos: dict[str, int]
    other_requests: list[httpx.Request]
    connection_id: int


def _person(email="member") -> dict[str, str]:
    return _headers(token=_id_token(email=f"{email}@example.com"))


def _tool_call(
    env: _Board, name: str, *, email: str = "member", arguments: dict[str, Any] | None = None
) -> httpx.Response:
    response: httpx.Response = env.client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "method": "tools/call",
            "id": 1,
            "params": {"name": f"cfactory_{name}", "arguments": arguments or {}},
        },
        headers=_headers(_SERVICE, token=_id_token(email=f"{email}@example.com")),
    )
    return response


def _tool_result(response: httpx.Response) -> Any:
    assert response.status_code == 200, response.text
    return json.loads(response.json()["result"]["content"][0]["text"])


@pytest.fixture
def board(monkeypatch, tmp_path):
    settings = _settings(
        workspace_root=str(tmp_path),
        investigations="on",
        github_token="fake-provider-key",  # noqa: S106 — fake provider
        mcp_secret=_COCKPIT,
        mcp_legacy_secret_mode="allow",  # noqa: S106 — legacy mode flag, not a secret
    )
    _stub_jwks(monkeypatch)
    keystore = KeyStore(parse_api_keys(settings.api_keys))
    for module in (
        access,
        config,
        app_module,
        enterprise,
        mcp,
        github_sync,
        issue_import,
        routes_connect,
        routes_git_config,
        routes_investigations,
        routes_services,
    ):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
    monkeypatch.setattr(app_module, "get_keystore", lambda: keystore)
    monkeypatch.setattr(mcp, "get_keystore", lambda: keystore)
    monkeypatch.setattr(routes_services, "build_adapters", list)

    def make(name: str, *, seed: bool = True) -> _Board:
        store = CardStore(f"sqlite:///{tmp_path / (name + '-cards.db')}")
        audit = AuditStore(
            f"sqlite:///{tmp_path / (name + '-audit.db')}",
            hmac_secret="test-access",  # noqa: S106
        )
        connection = store.create_connection(
            GitConnectionCreate(provider="github", base_url="https://gh.test")
        )
        projects = (
            ("editable", "visible", "managed", "alternate", "private")
            if seed
            else (
                "editable",
                "visible",
                "managed",
                "alternate",
            )
        )
        repos = {
            project: store.create_repository(
                connection.id,
                GitRepositoryCreate(project=f"acme/{project}", aifactory_project_id=project),
            ).id
            for project in projects
        }
        if seed:
            store.create(
                CardCreate(card_key="PRIVATE", title="hidden", repository_id=repos["private"]),
                project_id="private",
            )
            store.create_investigation_card(
                title="investigation",
                description="Inspect the build",
                repository_id=repos["private"],
                binding={
                    "aifactory_project_id": "private",
                    "repo": "acme/private",
                    "repository_id": repos["private"],
                },
            )
        other_requests: list[httpx.Request] = []

        def respond(request):
            if request.url.host == "grants.test":
                email = json.loads(request.content)["email"]
                return httpx.Response(
                    200,
                    json=_RESPONSE
                    | {
                        "org_admin": email.startswith("owner@"),
                        "projects": []
                        if email.startswith("outsider@")
                        else [*_RESPONSE["projects"], {"id": "alternate", "role": "member"}],
                    },
                )
            other_requests.append(request)
            if request.url.path == "/repos/acme/editable":
                return httpx.Response(200, json={"default_branch": "main"})
            if request.url.path == "/repos/acme/editable/commits/main":
                return httpx.Response(200, json={"sha": "a" * 40})
            return httpx.Response(500)

        transport = httpx.MockTransport(respond)
        monkeypatch.setattr(mcp, "action_transport_dep", lambda: transport)
        monkeypatch.setattr(mcp, "cards_store_dep", lambda _tenant=None: store)
        app = app_module.create_app()
        app.dependency_overrides[keystore_dep] = lambda: keystore
        app.dependency_overrides[action_transport_dep] = lambda: transport
        app.dependency_overrides[cards_store_dep] = lambda: store
        app.dependency_overrides[audit_dep] = lambda: audit
        return _Board(TestClient(app), store, repos, other_requests, connection.id)

    return make


_CARD_ROUTES = [
    ("GET", "/api/cards", None),
    ("POST", "/api/cards", {"title": "new"}),
    ("POST", "/api/cards/import", None),
    ("GET", "/api/cards/sync-state", None),
    ("GET", "/api/cards/{card_key}", None),
    ("GET", "/api/cards/{card_key}/comments", None),
    (
        "POST",
        "/api/cards/{card_key}/comments",
        {"repository_id": 1, "issue_ref": "acme/managed#1", "body": "hello"},
    ),
    ("PATCH", "/api/cards/{card_key}", {"title": "edited"}),
    ("DELETE", "/api/cards/{card_key}", None),
    ("POST", "/api/cards/{card_key}/sync-github", None),
    ("POST", "/api/cards/{card_key}/actions/plan", None),
    ("POST", "/api/cards/{card_key}/actions/code", None),
    ("POST", "/api/cards/{card_key}/actions/test", None),
    ("POST", "/api/cards/{card_key}/actions/run", None),
    ("POST", "/api/cards/{card_key}/actions/issue-state", {"wanted": "closed"}),
    (
        "POST",
        "/api/cards/{card_key}/actions/stop",
        {
            "repository_id": None,
            "stage": "code",
            "run_id": "run",
            "expected_revision": 1,
        },
    ),
    ("GET", "/api/cards/{card_key}/stages/{stage}/runs/{run_id}", None),
    ("GET", "/api/cards/{card_key}/plan", None),
    (
        "POST",
        "/api/cards/{card_key}/actions/revise-plan",
        {
            "repository_id": None,
            "run_id": "r-1",
            "expected_revision": 1,
            "expected_version": "v",
            "description": "New",
        },
    ),
    ("POST", "/api/investigations/cards", {"request": "Inspect the build", "repository_id": 1}),
    (
        "POST",
        "/api/cards/{key}/actions/investigate",
        {
            "request": "Inspect the build",
            "sha": "a" * 40,
            "test_command": None,
        },
    ),
    ("GET", "/api/cards/{key}/investigate", None),
    ("GET", "/api/cards/{key}/investigate/{run_id}", None),
    ("GET", "/api/cards/{key}/investigate/{run_id}/logs", None),
    ("POST", "/api/cards/{key}/investigate/{run_id}/lease", None),
    ("POST", "/api/cards/{key}/investigate/{run_id}/stop", None),
    ("GET", "/api/tenants/{tenant}/projects", None),
    ("GET", "/api/tenants/{tenant}/projects/resolve", None),
    ("GET", "/api/tenants/{tenant}/cards/issue-state-pending", None),
]


def _mounted(app: Any) -> dict[tuple[str, str], tuple[str, ...]]:
    """(METHOD, path) -> tags, from the OpenAPI document.

    FastAPI 0.16x includes routers lazily, so ``app.routes`` no longer lists
    them; the schema is the public, version-independent route list.
    """
    return {
        (method.upper(), path): tuple(op.get("tags", ()))
        for path, item in app.openapi()["paths"].items()
        for method, op in item.items()
        if method in {"get", "post", "put", "patch", "delete"}
    }


def test_route_sweep_matches_invisible_and_missing(board):
    hidden = board("hidden")
    missing = board("missing", seed=False)
    mounted = {
        key
        for key in _mounted(hidden.client.app)
        if key[1].startswith(
            (
                "/api/cards",
                "/api/investigations/cards",
                "/api/tenants/{tenant}/projects",
                "/api/tenants/{tenant}/cards/",
            )
        )
    }
    assert mounted == {(method, path) for method, path, _ in _CARD_ROUTES}
    headers = _person("outsider")
    for method, path, payload in _CARD_ROUTES:
        url = path.format(
            card_key="PRIVATE", key="FCT-1", stage="code", run_id="run", tenant="default"
        )
        url += "?run_id=run" if path.endswith("{card_key}/plan") else ""
        if url.endswith("/resolve"):
            url += "?ref=private"
        a = hidden.client.request(method, url, json=payload, headers=headers)
        b = missing.client.request(method, url, json=payload, headers=headers)
        actual, baseline = a.json(), b.json()
        if path.endswith("sync-state"):
            actual.pop("now")
            baseline.pop("now")
        assert (a.status_code, actual) == (b.status_code, baseline), (method, url, a.text, b.text)
        if path == "/api/cards/{key}/actions/investigate":
            assert (a.status_code, a.json()) == (
                409,
                {"detail": {"reason": "not_investigation_card"}},
            )
        elif "{key}" in path or "{card_key}" in path:
            assert a.status_code == 404
        elif path == "/api/investigations/cards":
            assert a.status_code == 404  # hidden repository = unknown repository
        elif method == "POST":
            assert a.status_code == 403
        elif path == "/api/cards":
            assert a.json() == {"count": 0, "cards": []}
        elif path.endswith("sync-state"):
            assert a.json()["repositories"] == []
        elif path.endswith("issue-state-pending"):
            assert a.json() == {"pending": []}
        elif path.endswith("resolve"):
            assert a.json() == {"error": "unknown"}
        else:
            assert a.json() == []
    assert hidden.other_requests == missing.other_requests == []


def test_a_comment_needs_the_role_on_the_repositorys_project(board):
    env = board("roles")
    env.store.create(
        CardCreate(
            card_key="crossed",
            title="crossed",
            repository_id=env.repos["visible"],
            issue_ref="acme/visible#1",
        ),
        project_id="editable",
    )
    comment = {"repository_id": env.repos["visible"], "issue_ref": "acme/visible#1", "body": "hi"}

    posted = env.client.post("/api/cards/crossed/comments", json=comment, headers=_person())

    assert posted.status_code == 403
    assert env.other_requests == []


def test_card_roles_and_explicit_project_assignment(board):
    env = board("roles")
    for project in ("visible", "editable", "managed"):
        env.store.create(
            CardCreate(
                card_key=project,
                title=project,
                repository_id=env.repos[project],
                issue_ref="acme/managed#1" if project == "managed" else None,
            ),
            project_id=project,
        )
    env.store.scoped("other").create(
        CardCreate(card_key="other-tenant", title="other tenant"), project_id="editable"
    )
    headers = _person()
    listing = env.client.get("/api/cards", headers=headers).json()
    assert listing["count"] == 3
    assert {card["card_key"] for card in listing["cards"]} == {"visible", "editable", "managed"}
    assert env.client.get("/api/cards/other-tenant", headers=headers).status_code == 404
    assert env.client.get("/api/cards/visible", headers=headers).status_code == 200
    assert (
        env.client.patch("/api/cards/visible", json={"title": "no"}, headers=headers).status_code
        == 403
    )
    assert (
        env.client.patch("/api/cards/editable", json={"title": "yes"}, headers=headers).status_code
        == 200
    )
    comment = {"repository_id": env.repos["visible"], "issue_ref": "a/b#1", "body": "hi"}
    posted = env.client.post("/api/cards/visible/comments", json=comment, headers=headers)
    assert posted.status_code == 403
    assert env.other_requests == []
    denied = env.client.patch("/api/cards/managed", json={"project_id": None}, headers=headers)
    assert (denied.status_code, denied.json()) == (403, {"detail": "Org admin required"})
    assigned = env.client.patch(
        "/api/cards/managed", json={"project_id": "private"}, headers=_person("owner")
    )
    assert assigned.status_code == 200 and assigned.json()["project_id"] == "private"
    assert assigned.json()["issue_ref"] == "acme/managed#1"
    assert env.client.get("/api/cards/managed", headers=headers).status_code == 404
    refused = env.client.delete("/api/cards/editable", headers=headers)
    assert refused.status_code == 403
    env.store.create(CardCreate(card_key="to-delete", title="t"), project_id="managed")
    deleted = env.client.delete("/api/cards/to-delete", headers=headers)
    assert deleted.status_code == 200
    visible = env.client.get("/api/tenants/default/projects", headers=headers).json()
    assert {project["id"] for project in visible} == {"visible", "editable", "managed", "alternate"}
    assert env.other_requests == []


def test_member_can_create_and_read_investigation(board):
    env = board("investigation")
    body = {"request": "Inspect the build", "repository_id": env.repos["editable"]}
    created = env.client.post("/api/investigations/cards", json=body, headers=_person())
    assert created.status_code == 200, created.text
    card = created.json()
    assert card["project_id"] == "editable"
    read = env.client.get(f"/api/cards/{card['card_key']}", headers=_person())
    assert read.status_code == 200 and read.json()["project_id"] == card["project_id"]
    body["repository_id"] = env.repos["visible"]
    assert (
        env.client.post("/api/investigations/cards", json=body, headers=_person()).status_code
        == 403
    )
    # Review P3-2: a repository in a hidden project answers like an unknown one.
    hidden_repo = env.client.post(
        "/api/investigations/cards",
        json={**body, "repository_id": env.repos["private"]},
        headers=_person(),
    )
    unknown_repo = env.client.post(
        "/api/investigations/cards",
        json={**body, "repository_id": 999_999},
        headers=_person(),
    )
    assert (hidden_repo.status_code, hidden_repo.json()) == (
        unknown_repo.status_code,
        unknown_repo.json(),
    )
    assert hidden_repo.status_code == 404
    assert len(env.other_requests) == 2


def test_retarget_checks_destination_before_writing(board):
    env = board("retarget")
    card = env.store.create(
        CardCreate(title="work", repository_id=env.repos["editable"]), project_id="editable"
    )
    url = f"/api/cards/{card.card_key}"
    headers = _person()
    denied = env.client.patch(url, json={"repository_id": env.repos["visible"]}, headers=headers)
    assert denied.status_code == 403
    assert env.store.get(card.card_key).project_id == "editable"
    changed = env.client.patch(url, json={"repository_id": env.repos["alternate"]}, headers=headers)
    assert changed.status_code == 200 and changed.json()["project_id"] == "alternate"
    assert env.other_requests == []


def test_dispatch_promotion_and_sync_reject_before_upstream(board):
    env = board("dispatch")
    card = env.store.create(
        CardCreate(title="work", repository_id=env.repos["private"], tier="low"),
        project_id="editable",
    )
    base = f"/api/cards/{card.card_key}"
    for path in ("/actions/code", "/actions/run", "/sync-github"):
        assert env.client.post(base + path, headers=_person()).status_code == 403
    assert env.client.patch(base, json={"status": "ready"}, headers=_person()).status_code == 403
    assert env.store.get(card.card_key).status == "backlog"
    assert not env.store.get(card.card_key).stage_runs
    assert env.other_requests == []


def test_queued_stage_cannot_dispatch_after_project_reassignment(board):
    env = board("queued")
    card = env.store.create(
        CardCreate(title="work", repository_id=env.repos["editable"], tier="low"),
        project_id="editable",
    )
    queued = env.store.update(
        card.card_key,
        {
            "stage_runs": {
                "code": {
                    "status": "queued",
                    "repository_id": env.repos["alternate"],
                    "authorized_project_id": "alternate",
                }
            }
        },
    )
    assert queued is not None
    outcome = card_intake.dispatch_stage(
        env.store,
        queued,
        Stage.CODE,
        transport=httpx.MockTransport(
            lambda request: pytest.fail(f"unexpected request to {request.url}")
        ),
    )
    assert outcome["refused"] == "repository_project_changed"


def test_sync_create_patch_and_import_reject_mismatched_issue_project(board):
    env = board("issue-project")
    repository_id = env.repos["editable"]
    card = env.store.create(
        CardCreate(title="work", repository_id=repository_id, issue_ref="acme/private#1"),
        project_id="editable",
    )
    base = f"/api/cards/{card.card_key}"
    headers = _person()
    assert env.client.post(base + "/sync-github", headers=headers).status_code == 422
    assert (
        env.client.patch(base, json={"issue_ref": "acme/private#2"}, headers=headers).status_code
        == 409
    )
    assert (
        env.client.post(
            "/api/cards",
            json={
                "title": "new",
                "repository_id": repository_id,
                "issue_ref": "acme/private#3",
                "status": "ready",
                "tier": "low",
            },
            headers=headers,
        ).status_code
        == 422
    )
    assert (
        env.client.post(
            "/api/cards/import",
            params={
                "repository_id": repository_id,
                "project": "acme/private",
            },
            headers=headers,
        ).status_code
        == 422
    )
    assert env.other_requests == []


def test_cockpit_cannot_get_credentials_or_use_legacy_mcp(board):
    env = board("handoff")
    for path in ("/api/settings/token", "/connect/vscode?redirect=vscode://an.extension&state=ok"):
        assert env.client.get(path, headers=_person(), follow_redirects=False).status_code == 403
        assert env.client.get(
            path, headers=_headers(_SERVICE), follow_redirects=False
        ).status_code in (200, 302)
    body = {"method": "tools/list", "id": 1, "jsonrpc": "2.0"}
    assert env.client.post("/mcp", json=body, headers=_headers()).status_code == 403
    assert env.client.post("/mcp", json=body, headers=_headers(_SERVICE)).status_code == 200


def test_git_and_service_mutations_require_org_admin_in_grants_mode(board):
    env = board("settings")
    mutators = {
        key
        for key, tags in _mounted(env.client.app).items()
        if "git-config" in tags and key[0] != "GET"
    }
    assert len(mutators) == 16
    for method, path in sorted(mutators):
        url = path.format(
            tenant="default",
            connection_id=env.connection_id,
            repository_id=env.repos["editable"],
        )
        response = env.client.request(method, url, headers=_person())
        assert (response.status_code, response.json()) == (403, {"detail": "Org admin required"}), (
            method,
            url,
            response.text,
        )
    service = "/api/services/aifactory"
    payload = {"url": "https://new.test"}
    denied = env.client.put(service, json=payload, headers=_person())
    assert (denied.status_code, denied.json()) == (403, {"detail": "Org admin required"})
    repo = f"/api/tenants/default/git-repositories/{env.repos['editable']}"
    for headers in (_person("owner"), _headers(_SERVICE)):
        assert (
            env.client.patch(
                repo, json={"default_labels": ["managed"]}, headers=headers
            ).status_code
            == 200
        )
        assert env.client.put(service, json=payload, headers=headers).status_code == 200


def test_pending_issue_states_obey_the_same_grants_over_rest_and_mcp(board):
    env = board("pending-issue-states")
    for project in ("visible", "private"):
        card = env.store.create(
            CardCreate(
                card_key=f"PENDING-{project.upper()}", title=project, issue_ref=f"acme/{project}#1"
            ),
            project_id=project,
        )
        env.store.update(card.card_key, {"issue_state_wanted": "closed", "issue_state_rev": 1})
    route = "/api/tenants/default/cards/issue-state-pending"
    for email, expected in (
        ("outsider", set()),
        ("member", {"PENDING-VISIBLE"}),
        ("owner", {"PENDING-VISIBLE", "PENDING-PRIVATE"}),
    ):
        rest = env.client.get(route, headers=_person(email)).json()
        tool = _tool_result(_tool_call(env, "list_pending_issue_states", email=email))
        assert tool == rest
        assert {item["card_key"] for item in rest["pending"]} == expected
    assert env.other_requests == []


def test_registry_catalog_and_repository_reads_obey_grants_over_rest_and_mcp(board, monkeypatch):
    env = board("catalog")
    env.store.set_default_repository(env.repos["private"])
    settings = _settings(aifactory_registry="org-one:registry-key")
    monkeypatch.setattr(routes_projects, "get_settings", lambda: settings)
    monkeypatch.setattr(mcp, "get_settings", lambda: settings)
    monkeypatch.setattr(registry, "_snapshots", {})
    snapshot = tuple(
        registry.RegistryProject(
            id=project,
            slug=f"registry-{project}",
            name=project,
            team_id=None,
            archived=False,
            repositories=(),
        )
        for project in ("visible", "private")
    )
    monkeypatch.setattr(registry, "fetch_registry", lambda *_args, **_kwargs: snapshot)
    rest = "/api/tenants/default"
    expected = {"editable", "visible", "managed", "alternate"}

    def tool(name, email):
        return _tool_result(_tool_call(env, name, email=email))

    headers = _person()
    projects = env.client.get(f"{rest}/projects", headers=headers).json()
    assert {p["id"] for p in projects} == expected
    assert {p["id"] for p in tool("list_projects", "member")} == expected
    assert env.client.get(
        f"{rest}/projects/resolve", params={"ref": "registry-private"}, headers=headers
    ).json() == {"error": "unknown"}
    for route, name in (
        ("git-repositories", "list_git_repositories"),
        ("git-connections", "list_git_connections"),
    ):
        for email, allowed in (("member", expected), ("owner", expected | {"private"})):
            listing = env.client.get(f"{rest}/{route}", headers=_person(email)).json()
            assert tool(name, email) == listing
            repos = (
                listing["repositories"]
                if "repositories" in listing
                else listing["connections"][0]["repositories"]
            )
            assert {repo["aifactory_project_id"] for repo in repos} == allowed
            assert listing["default_repository_id"] == (
                env.repos["private"] if email == "owner" else None
            )
            if route == "git-connections":
                # The cockpit claims no repository is missing only from a full list (#743).
                assert listing["restricted"] is (email == "member")
    assert env.other_requests == []


@pytest.mark.parametrize(
    "patch", [{"repository_id": None}, {"issue_ref": None}, {"issue_ref": "acme/editable#2"}]
)
def test_grants_mode_locks_tracked_issue_target(board, patch):
    env = board("target-lock")
    card = env.store.create(
        CardCreate(
            title="tracked", repository_id=env.repos["editable"], issue_ref="acme/editable#1"
        ),
        project_id="editable",
    )
    before = env.store.get(card.card_key)
    response = env.client.patch(f"/api/cards/{card.card_key}", json=patch, headers=_person())
    assert (response.status_code, response.json()) == (409, {"detail": "target_locked"})
    assert env.store.get(card.card_key) == before
    assert env.other_requests == []


def _lost_issue_create(env: _Board, repository: str, project_id: str) -> Card:
    """A card whose issue create lost its answer, pinned to *repository* (#646)."""
    card = env.store.create(
        CardCreate(title="lost", repository_id=env.repos[repository]), project_id=project_id
    )
    lost = httpx.MockTransport(lambda _request: httpx.Response(504))
    assert not github_sync.sync_card(env.store, card, transport=lost)["ok"]
    pending = env.store.get(card.card_key)
    assert pending.issue_create_attempt
    return pending


@pytest.mark.parametrize(("destination", "status"), [("alternate", 200), ("visible", 403)])
def test_grants_release_needs_membership_of_the_destination_project(
    board: Any, destination: str, status: int
) -> None:
    env = board("release")
    card = _lost_issue_create(env, "editable", "editable")
    env.store.delete_repository(env.repos["editable"])

    response = env.client.patch(
        f"/api/cards/{card.card_key}",
        json={"repository_id": env.repos[destination]},
        headers=_person(),
    )

    assert response.status_code == status, response.text
    after = env.store.get(card.card_key)
    if status == 200:
        assert (after.repository_id, after.issue_create_attempt) == (env.repos[destination], None)
    else:
        assert after == card


@pytest.mark.parametrize(("pinned", "status"), [("editable", 409), ("private", 403)])
def test_grants_retarget_on_existing_pinned_target_is_not_released(
    board: Any, pinned: str, status: int
) -> None:
    """A caller who may not see the pinned target gets 403, not target_locked (#646)."""
    env = board("pinned")
    card = _lost_issue_create(env, pinned, "editable")

    response = env.client.patch(
        f"/api/cards/{card.card_key}",
        json={"repository_id": env.repos["alternate"]},
        headers=_person(),
    )

    assert response.status_code == status, response.text
    assert env.store.get(card.card_key) == card


def test_legacy_git_config_hides_default_project_in_rest_and_mcp(board):
    env = board("private-default")
    repo_id = env.repos["private"]
    env.store.set_default_repository(repo_id)
    env.store.update_repository(repo_id, GitRepositoryUpdate(intake_project="acme/private-issues"))
    env.store.record_connection_verification(env.connection_id, error="Unable to read acme/private")
    for email, expected in (
        ("member", (None, None, None, None)),
        (
            "owner",
            ("acme/private", "acme/private-issues", "private", "Unable to read acme/private"),
        ),
    ):
        response = env.client.get("/api/tenants/default/git-config", headers=_person(email))
        assert response.status_code == 200
        config = response.json()
        assert _tool_result(_tool_call(env, "get_git_config", email=email)) == config
        fields = ("project", "intake_project", "aifactory_project_id", "verify_error")
        assert tuple(config[key] for key in fields) == expected
    assert env.other_requests == []


def test_mcp_catalog_authorization_failure_returns_json_rpc_error(board, monkeypatch):
    env = board("catalog-401")

    def require_identity(**_kwargs):
        raise HTTPException(401, "Verified ID token required")

    monkeypatch.setattr(mcp, "card_access_dep", require_identity)
    response = _tool_call(env, "list_git_connections")
    assert response.status_code == 200
    assert response.json() == {
        "jsonrpc": "2.0",
        "id": 1,
        "error": {"code": -32000, "message": "Verified ID token required", "data": {"status": 401}},
    }


@pytest.mark.parametrize("surface", ["rest", "mcp"])
def test_import_toggle_requires_org_admin_in_grants_mode(board, surface):
    env = board("import-toggle")
    repo_id = env.repos["editable"]
    url = f"/api/tenants/default/git-repositories/{repo_id}"
    patch = {"import_enabled": False}
    if surface == "rest":
        denied = env.client.patch(url, json=patch, headers=_person())
        assert (denied.status_code, denied.json()) == (403, {"detail": "Org admin required"})
    else:
        denied = _tool_call(
            env, "update_git_repository", arguments={"repository_id": repo_id, **patch}
        )
        assert denied.status_code == 200
        assert denied.json()["error"] == {
            "code": -32000,
            "message": "Org admin required",
            "data": {"status": 403},
        }
    assert env.store.repository(repo_id).import_enabled
    if surface == "rest":
        response = env.client.patch(url, json=patch, headers=_person("owner"))
        assert response.status_code == 200
        updated = response.json()
    else:
        updated = _tool_result(
            _tool_call(
                env,
                "update_git_repository",
                email="owner",
                arguments={"repository_id": repo_id, **patch},
            )
        )
    assert updated["import_enabled"] is False
    assert not env.store.repository(repo_id).import_enabled


_MCP_GIT_MUTATORS = (
    "cfactory_set_git_config",
    "cfactory_verify_git_config",
    "cfactory_set_git_credential",
    "cfactory_delete_git_credential",
    "cfactory_create_git_connection",
    "cfactory_update_git_connection",
    "cfactory_delete_git_connection",
    "cfactory_verify_git_connection",
    "cfactory_set_git_connection_credential",
    "cfactory_delete_git_connection_credential",
    "cfactory_start_git_install",
    "cfactory_delete_git_install",
    "cfactory_create_git_repository",
    "cfactory_update_git_repository",
    "cfactory_delete_git_repository",
    "cfactory_set_default_git_repository",
)


@pytest.mark.parametrize("tool_name", _MCP_GIT_MUTATORS)
def test_mcp_git_mutations_require_org_admin_in_grants_mode(board, tool_name):
    env = board(f"mcp-git-{tool_name}")
    denied = _tool_call(env, tool_name.removeprefix("cfactory_"))
    assert denied.status_code == 200
    assert denied.json()["error"] == {
        "code": -32000,
        "message": "Org admin required",
        "data": {"status": 403},
    }
    assert env.other_requests == []


def test_mcp_git_repository_refusals_leave_store_unchanged(board):
    env = board("mcp-git-unchanged")
    repo_id = env.repos["editable"]
    before = [repository_view(repo) for repo in env.store.repositories()]
    expected_error = {
        "code": -32000,
        "message": "Org admin required",
        "data": {"status": 403},
    }
    denied_update = _tool_call(
        env,
        "update_git_repository",
        arguments={"repository_id": repo_id, "aifactory_project_id": "private"},
    )
    assert denied_update.status_code == 200
    assert denied_update.json()["error"] == expected_error
    assert env.store.repository(repo_id).aifactory_project_id == "editable"

    denied_create = _tool_call(
        env,
        "create_git_repository",
        arguments={
            "connection_id": env.connection_id,
            "project": "acme/created-by-member",
            "aifactory_project_id": "private",
        },
    )
    assert denied_create.status_code == 200
    assert denied_create.json()["error"] == expected_error
    assert [repository_view(repo) for repo in env.store.repositories()] == before
    assert env.other_requests == []


def test_mcp_git_capabilities_allowed_for_non_admin_in_grants_mode(board):
    env = board("mcp-git-capabilities")
    result = _tool_result(_tool_call(env, "git_capabilities"))
    assert result == capability_matrix().model_dump()
    assert env.other_requests == []


def test_mcp_org_admin_tools_cover_every_git_write_tool():
    expected = {
        name for name, scope in mcp.TOOL_SCOPES.items() if "git" in name and scope == WRITE
    } - {"cfactory_sync_card_github"}
    assert expected == mcp._ORG_ADMIN_TOOLS
    assert frozenset(_MCP_GIT_MUTATORS) == mcp._ORG_ADMIN_TOOLS


def test_patch_resolves_target_before_card_lock(board, monkeypatch):
    env = board("patch-before-lock")
    card = env.store.create(
        CardCreate(title="work", repository_id=env.repos["editable"]),
        project_id="editable",
    )
    monkeypatch.setattr(card_ops, "_github", lambda _store, _ctx, c, _transport: c)

    in_update = False
    recorded: list[tuple[str, bool]] = []
    real_update = CardStore.update
    real_project_id = CardStore.project_id_for_card_create
    real_git_target = CardStore.git_target_for_card

    def tracked_update(self, *args, **kwargs):
        nonlocal in_update
        in_update = True
        try:
            return real_update(self, *args, **kwargs)
        finally:
            in_update = False

    def tracked_project_id(self, *args, **kwargs):
        recorded.append(("project_id_for_card_create", in_update))
        return real_project_id(self, *args, **kwargs)

    def tracked_git_target(self, *args, **kwargs):
        recorded.append(("git_target_for_card", in_update))
        return real_git_target(self, *args, **kwargs)

    monkeypatch.setattr(CardStore, "update", tracked_update)
    monkeypatch.setattr(CardStore, "project_id_for_card_create", tracked_project_id)
    monkeypatch.setattr(CardStore, "git_target_for_card", tracked_git_target)

    url = f"/api/cards/{card.card_key}"
    headers = _person()
    retargeted = env.client.patch(
        url, json={"repository_id": env.repos["alternate"]}, headers=headers
    )
    assert retargeted.status_code == 200, retargeted.text
    assert retargeted.json()["project_id"] == "alternate"
    after_retarget = len(recorded)

    promoted = env.client.patch(url, json={"status": "ready"}, headers=headers)
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["status"] == "ready"

    assert recorded
    assert {name for name, _ in recorded} == {
        "project_id_for_card_create",
        "git_target_for_card",
    }
    assert any(name == "git_target_for_card" for name, _ in recorded[after_retarget:])
    assert all(held is False for _, held in recorded)


def test_the_plan_tools_obey_the_same_grants_over_rest_and_mcp(board):
    env = board("plan-tools")
    body = {
        "run_id": "r-1",
        "expected_revision": 1,
        "expected_version": "v",
        "description": "New",
    }
    for project, reads, writes in (
        ("editable", 409, 200),
        ("visible", 409, 403),
        ("private", 404, 404),
    ):
        key = env.store.create(
            CardCreate(title=project, repository_id=env.repos[project]), project_id=project
        ).card_key
        names = {"repository_id": env.repos[project], "run_id": "r-1"}
        read = env.client.get(f"/api/cards/{key}/plan", params=names, headers=_person())
        write = env.client.post(
            f"/api/cards/{key}/actions/revise-plan",
            json={**names, **body},
            headers=_person(),
        )
        assert (read.status_code, write.status_code) == (reads, writes), (read.text, write.text)
        arguments = {**names, **body, "card_key": key}
        got = _tool_result(_tool_call(env, "get_card_plan", arguments={**names, "card_key": key}))
        put = _tool_call(env, "revise_plan", arguments=arguments).json()
        if project == "private":
            assert "no card" in got["error"]
            assert "no card" in json.dumps(put)
        else:
            assert got["reason"] == "run_not_found"
            assert ("run_not_found" in json.dumps(put)) == (project == "editable")
            assert ("Insufficient project role" in json.dumps(put)) == (project == "visible")
    assert env.other_requests == []
