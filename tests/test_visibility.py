"""Which project a work item belongs to, and what may feed that decision (#636).

Also holds the grants environment the route and socket tests share.
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cfactory import (
    access,
    audit,
    auth,
    cards,
    config,
    grants,
    progress,
    registry,
    store as store_module,
    visibility,
    ws,
)
from cfactory.adapters import AdapterItem, AIFactoryAdapter
from cfactory.api_deps import action_transport_dep
from cfactory.app import create_app
from cfactory.db import alembic_config
from cfactory.git_connections import GitConnectionCreate, GitRepositoryCreate
from cfactory.models import CompletionEvent, Service, ServiceState
from cfactory.upstream_ws import parse_upstream_message
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from test_enterprise import ISSUER, _id_token, _stub_jwks

COCKPIT_KEY = "cfk_browser00000000000"
FACTORY_KEY = "cfk_factory00000000000"
KEYS = f"{COCKPIT_KEY}:read,write,cockpit;{FACTORY_KEY}:read,write"
PEOPLE = {
    "alice": (False, {"p-alpha": "member"}),
    "vera": (False, {"p-alpha": "viewer"}),
    "bob": (False, {"p-beta": "member"}),
    "owner": (True, {}),
}


def reset_caches() -> None:
    config.reset_settings()
    store_module.reset_store()
    cards.reset_cards_store()
    auth.reset_keystore()
    audit.reset_audit_store()
    ws.get_manager.cache_clear()
    progress.reset_progress_hub()
    grants._cache.clear()
    registry._snapshots.clear()
    visibility._unavailable.clear()


class Env:
    """An app on a temp database, two projects with one repository each, and a
    fake grants service."""

    def __init__(self, monkeypatch, tmp_path, **environ: str | None) -> None:
        self.monkeypatch = monkeypatch
        self.url = f"sqlite:///{tmp_path / 'cfactory.db'}"
        values = {
            "DATABASE_URL": self.url,
            "WORKSPACE_ROOT": str(tmp_path),
            "OIDC_ISSUER": ISSUER,
            "OIDC_AUDIENCE": "cfactory",
            "API_KEYS": KEYS,
            "AIFACTORY_GRANTS": "org-one:test-grants-credential",
            "AIFACTORY_GRANTS_URL": "https://grants.test",
            "AUDIT_HMAC_SECRET": "test-audit-credential",
        } | environ
        for name, value in values.items():
            if value is None:
                monkeypatch.delenv(f"CFACTORY_{name}", raising=False)
            else:
                monkeypatch.setenv(f"CFACTORY_{name}", value)
        reset_caches()
        _stub_jwks(monkeypatch)
        self.down: set[str] = set()
        self.people = {name: (admin, dict(roles)) for name, (admin, roles) in PEOPLE.items()}
        self.upstream: list[httpx.Request] = []
        self.on_upstream = None
        self.transport = httpx.MockTransport(self._respond)
        self.store = store_module.get_store()
        self.cards = cards.get_cards_store()
        self.connection = self.cards.create_connection(
            GitConnectionCreate(provider="github", base_url="https://gh.test")
        )
        self.repos = {
            name: self.cards.create_repository(
                self.connection.id,
                GitRepositoryCreate(project=f"acme/{name}", aifactory_project_id=f"p-{name}"),
            )
            for name in ("alpha", "beta")
        }
        self.app = create_app()
        self.app.dependency_overrides[action_transport_dep] = lambda: self.transport
        self.client = TestClient(self.app)

    def _respond(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "grants.test":
            person = json.loads(request.content)["email"].split("@")[0]
            if person in self.down:
                return httpx.Response(500)
            admin, roles = self.people[person]
            return httpx.Response(
                200,
                json={
                    "org_id": "org-one",
                    "org_admin": admin,
                    "projects": [{"id": p, "role": r} for p, r in roles.items()],
                },
            )
        self.upstream.append(request)
        if self.on_upstream is not None:
            self.on_upstream(request)
        return httpx.Response(200, json={"id": request.url.path.split("/")[-1]} | _UNPAUSED)

    def event(self, key: str, repo: str | None, **fields: object) -> None:
        """A completion event a factory key vouched for."""
        event = CompletionEvent(
            correlation_key=key,
            **{"service": "aifactory", "task_id": f"t-{key}", "status": "human_review"}
            | {"repo": repo}
            | fields,
        )
        self.store.upsert_from_event(event)

    def items(self) -> None:
        """One item per project, and one no project claims."""
        self.event("alpha-1", "acme/alpha")
        self.event("beta-1", "acme/beta")
        self.event("loose-1", None)


_UNPAUSED = {"reviewReason": None}


def headers(person: str | None = None, key: str = COCKPIT_KEY, **claims: object) -> dict[str, str]:
    out = {"Authorization": f"Bearer {key}", "Origin": "http://testserver"}
    if person is not None:
        token = _id_token(email=f"{person}@example.com", **claims)
        out["X-Forwarded-Id-Token"] = f"Bearer {token}"
    return out


@pytest.fixture
def make_env(monkeypatch, tmp_path):
    yield lambda **environ: Env(monkeypatch, tmp_path, **environ)
    reset_caches()


@pytest.fixture
def env(make_env):
    return make_env()


def _project(env: Env, key: str) -> str | None:
    table = visibility.repo_table(env.cards, config.get_settings())
    return visibility.project_of(env.store.reports([key])[key], table)


# ── the rule ─────────────────────────────────────────────────────────────────

_TABLE = {
    "acme/alpha": [("github", "p-alpha")],
    "acme/beta": [("github", "p-beta")],
    "acme/twice": [("github", "p-alpha"), ("gitlab", "p-beta")],
    "acme/half": [("github", "p-alpha"), ("gitlab", None)],
}


@pytest.mark.parametrize(
    ("reports", "project"),
    [
        ({"a:1": ["acme/alpha"]}, "p-alpha"),
        ({"a:1": ["ACME/Alpha"], "t:2": ["github:acme/alpha"]}, "p-alpha"),
        ({}, None),
        ({"legacy": [], "a:1": ["acme/alpha"]}, None),
        ({"a:1": ["acme/alpha"], "a:2": []}, None),
        ({"a:1": ["acme/alpha", "acme/unknown"]}, None),
        ({"a:1": ["acme/alpha"], "a:2": ["acme/beta"]}, None),
        ({"a:1": ["acme/twice"]}, None),
        ({"a:1": ["acme/half"]}, None),
        ({"a:1": ["github:acme/twice"]}, "p-alpha"),
        ({"a:1": ["gitlab:acme/alpha"]}, None),
        ({"a:1": [":acme/alpha"]}, None),
        ({"a:1": ["https://github.com/acme/alpha"]}, None),
    ],
)
def test_project_of(reports, project):
    assert visibility.project_of(reports, _TABLE) == project


# ── the store ────────────────────────────────────────────────────────────────


def test_a_row_from_before_the_column_stays_admin_only(env):
    env.event("alpha-1", "acme/alpha")
    with env.store._engine.begin() as conn:
        conn.execute(text("UPDATE work_items SET repo_reports = NULL"))
    env.event("alpha-1", "acme/alpha")
    assert env.store.reports(["alpha-1"])["alpha-1"]["legacy"] == []
    assert _project(env, "alpha-1") is None


def test_reports_are_only_added_and_stay_out_of_the_model(env):
    env.event("alpha-1", "acme/alpha")
    env.event("alpha-1", "acme/beta")
    env.event("alpha-1", None)
    assert env.store.reports(["alpha-1"]) == {
        "alpha-1": {"aifactory:t-alpha-1": ["acme/alpha", "acme/beta"]}
    }
    assert "repo_reports" not in env.store.get("alpha-1").model_dump()


def test_a_no_op_poll_records_the_writer_and_keeps_the_stall_clock(env):
    state = ServiceState(task_id="t-1", status="coding")
    env.store.upsert_snapshot("k", Service.AIFACTORY, state)
    before = env.store.get("k").updated_at
    state.repo = "acme/alpha"
    env.store.upsert_snapshot("k", Service.AIFACTORY, state)
    assert env.store.reports(["k"])["k"] == {"aifactory:t-1": ["acme/alpha"]}
    assert env.store.get("k").updated_at == before


def test_concurrent_writers_both_survive(env):
    env.event("alpha-1", "acme/alpha")
    threads = [
        threading.Thread(target=env.event, args=("alpha-1", "acme/alpha"), kwargs={"task_id": name})
        for name in ("one", "two")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    writers = env.store.reports(["alpha-1"])["alpha-1"]
    assert {"aifactory:one", "aifactory:two"} <= set(writers)


@pytest.mark.parametrize("change", ["writer", "completion"])
def test_a_conditional_delete_spares_a_changed_row(env, change):
    env.event("alpha-1", "acme/alpha")
    seen = env.store.version("alpha-1")
    if change == "writer":
        env.event("alpha-1", "acme/alpha", task_id="other")
    else:
        env.event("alpha-1", "acme/alpha", status="done", id="second")
    stale = env.store.delete("alpha-1", seen)
    assert stale is False
    assert env.store.get("alpha-1") is not None
    current = env.store.delete("alpha-1", env.store.version("alpha-1"))
    assert current is True


def test_retenant_leaves_the_row_admin_only(env):
    env.event("alpha-1", "acme/alpha")
    env.cards.scoped("other").create_connection(
        GitConnectionCreate(provider="github", base_url="https://gh.test")
    )
    assert env.store.retenant("other", ["alpha-1"]) == 1
    assert env.store.reports(["alpha-1"])["alpha-1"]["retenant"] == []
    assert _project(env, "alpha-1") is None


def test_distrust_all_keeps_the_reports_and_hides_every_row(env):
    env.items()
    assert env.store.distrust_all("rollback") == 3
    env.event("alpha-1", "acme/alpha", id="later")
    assert env.store.reports(["alpha-1"])["alpha-1"] == {
        "aifactory:t-alpha-1": ["acme/alpha"],
        "rollback": [],
    }
    assert _project(env, "alpha-1") is None


@pytest.mark.parametrize(
    "bulk",
    [
        lambda store: store.distrust_all("rollback"),
        lambda store: store.retenant("other", ["alpha-1"]),
    ],
)
def test_a_writer_arriving_during_a_bulk_change_survives(env, monkeypatch, bulk):
    env.event("alpha-1", "acme/alpha")
    record = store_module._record
    other = threading.Thread(
        target=env.event, args=("alpha-1", "acme/alpha"), kwargs={"task_id": "late"}
    )

    def after_the_read(row, writer, repo=None):
        monkeypatch.setattr(store_module, "_record", record)
        other.start()
        other.join(timeout=0.3)  # held off by the lock the bulk change took
        record(row, writer, repo)

    monkeypatch.setattr(store_module, "_record", after_the_read)
    bulk(env.store)
    other.join()
    assert "aifactory:late" in env.store.reports(["alpha-1"])["alpha-1"]
    assert len(env.store.reports(["alpha-1"])["alpha-1"]) == 3


def test_a_completion_before_pruning_survives(env):
    env.event("k", "acme/alpha", status="stalled")
    later = datetime.now(UTC) + timedelta(days=2)
    env.event("k", "acme/alpha", status="coding", id="again")
    assert env.store.prune_dead(now=later) == 0
    env.event("k", "acme/alpha", service="tfactory", task_id="tf", status="running")
    env.store.prune_duplicate_stages(Service.AIFACTORY, {"t-k": "other-key"})
    assert set(env.store.reports(["k"])["k"]) == {"aifactory:t-k", "tfactory:tf"}


def test_the_column_is_added_to_an_existing_table(env):
    with env.store._engine.begin() as conn:
        conn.execute(text("ALTER TABLE work_items DROP COLUMN repo_reports"))
    reopened = store_module.WorkItemStore(env.url)
    assert "repo_reports" in {c["name"] for c in inspect(reopened._engine).get_columns("work_items")}


def test_migration_up_and_down(tmp_path):
    from alembic import command  # noqa: PLC0415

    url = f"sqlite:///{tmp_path / 'migrated.db'}"

    def columns() -> set[str]:
        return {c["name"] for c in inspect(create_engine(url)).get_columns("work_items")}

    command.upgrade(alembic_config(url), "head")
    assert "repo_reports" in columns()
    command.downgrade(alembic_config(url), "4a9f3e6b21c8")
    assert "repo_reports" not in columns()


# ── the repository table ─────────────────────────────────────────────────────


def _registry_project(project_id: str, *names: str) -> registry.RegistryProject:
    return registry.RegistryProject(
        id=project_id,
        slug=None,
        name=project_id,
        team_id=None,
        archived=False,
        repositories=tuple(
            registry.RegistryRepository(
                id=name,
                provider="github",
                instance="gh.test",
                namespace=f"acme/{name}",
                default_branch="main",
                role="code",
                primary=True,
                status="ok",
            )
            for name in names
        ),
    )


def test_a_failing_registry_maps_nothing(make_env, monkeypatch):
    env = make_env(AIFACTORY_REGISTRY="org-one:test-registry-credential")
    env.event("alpha-1", "acme/alpha")
    snapshot = (_registry_project("p-alpha", "alpha"),)
    monkeypatch.setattr(registry, "fetch_registry", lambda *_a, **_k: snapshot)
    assert _project(env, "alpha-1") == "p-alpha"
    monkeypatch.setattr(registry, "fetch_registry", lambda *_a, **_k: None)
    registry._snapshots["default"].refresh_after = 0
    settings = config.get_settings()
    assert registry.registry_projects(settings, "default", fresh_only=True) == []
    assert registry.registry_projects(settings, "default") == list(snapshot)
    assert _project(env, "alpha-1") is None


def test_a_manual_row_the_registry_moved_maps_to_neither(make_env, monkeypatch):
    env = make_env(AIFACTORY_REGISTRY="org-one:test-registry-credential")
    env.event("alpha-1", "acme/alpha")
    snapshot = (_registry_project("p-beta", "alpha"),)
    monkeypatch.setattr(registry, "fetch_registry", lambda *_a, **_k: snapshot)
    assert _project(env, "alpha-1") is None


@pytest.mark.parametrize("state", ["ok", "conflict"])
def test_a_repository_two_projects_list_maps_to_neither(make_env, monkeypatch, state):
    env = make_env(AIFACTORY_REGISTRY="org-one:test-registry-credential")
    env.event("alpha-1", "acme/alpha")
    other = _registry_project("p-beta", "alpha")
    claim = other.repositories[0].model_copy(update={"status": state})
    snapshot = (
        _registry_project("p-alpha", "alpha"),
        other.model_copy(update={"repositories": (claim,)}),
    )
    monkeypatch.setattr(registry, "fetch_registry", lambda *_a, **_k: snapshot)
    assert _project(env, "alpha-1") is None


def test_tasks_sharing_a_key_are_recorded_on_one_row(env, monkeypatch):
    env.event("k", "acme/alpha")
    items = [
        AdapterItem(correlation_key="k", service=Service.AIFACTORY, task_id=name)
        for name in ("one", "two")
    ]
    writing = env.store._writing
    transactions: list[int] = []

    def counted():
        transactions.append(1)
        return writing()

    monkeypatch.setattr(env.store, "_writing", counted)
    made = env.store.version("k")[0]
    both = {("k", "aifactory:one"): made, ("k", "aifactory:two"): made}
    assert env.store.record_writers(items) == both
    assert len(transactions) == 1
    assert {"aifactory:one", "aifactory:two"} <= set(env.store.reports(["k"])["k"])


# ── report sources and trust ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("body", "repo"),
    [
        ({"repo": "acme/alpha"}, "acme/alpha"),
        ({"correlation": {"repo": "acme/alpha"}}, "acme/alpha"),
        ({"repo": "acme/alpha", "correlation": {"repo": "acme/beta"}}, "acme/alpha"),
        ({"repo": 7}, None),
        ({"repo": None, "correlation": "nonsense"}, None),
    ],
)
def test_the_repository_is_read_from_either_place_and_never_serialized(body, repo):
    event = CompletionEvent(
        correlation_key="k", service="aifactory", task_id="t", status="done", **body
    )
    assert event.repo == repo
    assert "repo" not in event.model_dump()


def test_an_upstream_frame_records_its_repository():
    frame = json.dumps(
        {"task_id": "t", "status": "coding", "payload": {"correlation": {"repo": "acme/alpha"}}}
    )
    assert parse_upstream_message(Service.AIFACTORY, frame).repo == "acme/alpha"


def _post(env: Env, key: str | None, **body: object) -> httpx.Response:
    payload = {
        "correlation_key": "k",
        "service": "aifactory",
        "task_id": "t",
        "status": "coding",
        "repo": "acme/alpha",
    } | body
    auth_header = {} if key is None else {"Authorization": f"Bearer {key}"}
    return env.client.post("/api/events", json=payload, headers=auth_header)


def test_a_factory_report_is_trusted(env):
    assert _post(env, FACTORY_KEY).status_code == 200
    assert env.store.reports(["k"])["k"] == {"aifactory:t": ["acme/alpha"]}


def test_a_browser_key_may_not_write_events_under_grants(env):
    assert _post(env, COCKPIT_KEY).status_code == 403
    assert env.store.get("k") is None


@pytest.mark.parametrize(
    ("environ", "key"),
    [
        ({}, None),  # accepted in warn mode
        ({"API_KEYS": None, "API_DEV_OPEN": "true", "AIFACTORY_GRANTS": None}, None),  # dev-open
        ({"AIFACTORY_GRANTS": None}, COCKPIT_KEY),  # browser key, grants not on
    ],
)
def test_an_untrusted_report_leaves_the_row_admin_only(make_env, environ, key):
    env = make_env(**environ)
    assert _post(env, key).status_code == 200
    assert env.store.reports(["k"])["k"] == {"aifactory:t": [], "unauthenticated": []}


@pytest.mark.parametrize("trusted_first", [True, False])
def test_an_untrusted_report_under_a_trusted_writers_id(env, trusted_first):
    keys = [FACTORY_KEY, None] if trusted_first else [None, FACTORY_KEY]
    for number, key in enumerate(keys):
        assert _post(env, key, id=f"e{number}").status_code == 200
    assert "unauthenticated" in env.store.reports(["k"])["k"]
    assert _project(env, "k") is None


def test_the_timeline_carries_no_repo_key(env):
    _post(env, FACTORY_KEY)
    item = env.client.get("/api/workitems/k", headers=headers("owner")).json()
    assert item["timeline"] and "repo" not in item["timeline"][0]
    with env.client.websocket_connect("/api/ws", headers=headers("owner")) as socket:
        assert "repo" not in socket.receive_json()["items"][0]["timeline"][0]


def _tasks(*tasks: dict) -> AIFactoryAdapter:
    return AIFactoryAdapter(
        "http://ai",
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"tasks": list(tasks)})),
    )


def test_every_listed_task_is_recorded_before_its_progress_is_published(env, monkeypatch):
    task = {"status": "coding", "correlation_key": "k", "repo": "acme/alpha"}
    hub = progress.LiveProgressHub()
    recorded: list[set[str]] = []
    update = hub.update
    monkeypatch.setattr(
        hub,
        "update",
        lambda lp: (recorded.append(set(env.store.reports(["k"]).get("k", {}))), update(lp)),
    )
    adapter = _tasks(
        task | {"id": "old", "created_at": "2026-01-01T00:00:00"},
        task | {"id": "new", "created_at": "2026-02-01T00:00:00"},
    )
    changed = progress.poll_progress_once(hub, [adapter], env.store)
    assert recorded == [{"aifactory:old", "aifactory:new"}] * 2
    assert env.store.get("k").aifactory.task_id == "new"
    created = env.store.version("k")[0]
    assert [(lp.writer, lp.row) for lp in changed] == [
        ("aifactory:old", created),
        ("aifactory:new", created),
    ]
    assert "writer" not in changed[0].model_dump() and "row" not in changed[0].model_dump()


def test_grants_on_needs_an_issuer_a_closed_keystore_and_a_binding(env):
    settings, keystore = config.get_settings(), auth.get_keystore()
    assert access.grants_on(settings, keystore, "default")
    assert not access.grants_on(settings, keystore, "unbound")
    assert not access.grants_on(settings, auth.KeyStore({}, dev_open=True), "default")
