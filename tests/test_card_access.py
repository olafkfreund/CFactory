"""Step 3 project-authorization tests using signed ID tokens and fake grants."""

from __future__ import annotations

import json
from typing import Annotated

import httpx
import pytest
from cfactory import access, config, enterprise, grants, routes_services
from cfactory.api_deps import action_transport_dep
from cfactory.auth import KeyStore, keystore_dep, parse_api_keys
from cfactory.cards import Card
from cfactory.config import Settings
from fastapi import Depends, FastAPI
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
