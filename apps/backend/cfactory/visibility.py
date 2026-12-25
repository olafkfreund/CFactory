"""Which work items, progress records and live pushes a caller may see (#636).

A work item belongs to project P only when every writer reported a repository,
every reported repository is one connected to a project, and all give the same P.
Anything else has no project, which only org admins see. Outside grants mode
nothing is filtered: TENANT_ACCESS and the request's own store come back.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Annotated, Any
from urllib.parse import urlsplit

import httpx
from fastapi import Depends, Header, HTTPException, WebSocket
from starlette.concurrency import run_in_threadpool

from .access import (
    TENANT_ACCESS,
    CardAccess,
    Identity,
    access_for,
    card_access_dep,
    grants_on,
    identify,
)
from .api_deps import action_transport_dep, cards_store_dep, store_dep
from .auth import COCKPIT, KeyStore, extract_key, keystore_dep
from .cards import CardStore
from .config import Settings, cors_origins, get_settings, resolve_tenant
from .grants import GrantsUnavailable
from .reconcile import connection_index, match_repository
from .registry import registry_projects
from .store import Reports, WorkItemStore, writer_id

if TYPE_CHECKING:
    from .progress import LiveProgress

logger = logging.getLogger(__name__)

# Case-folded repository path -> (provider, project id) of each connected row.
RepoTable = Mapping[str, list[tuple[str, str | None]]]

_GRANTS_RETRY_SECONDS = 10.0
_ITEM_TTL_SECONDS = 5.0
_unavailable: dict[tuple[str, str | None], float] = {}  # identity -> do not ask before


def repo_table(cards: CardStore, settings: Settings) -> RepoTable:
    """The tenant's connected repositories. With a registry, a row keeps its
    project only while a fresh snapshot lists it under that project and no other."""
    bound = settings.registry_binding(cards.tenant) is not None
    # Refreshed first: reconciliation moves the rows read below.
    snapshot = (
        registry_projects(settings, cards.tenant, reconcile=cards.apply_registry, fresh_only=True)
        if bound
        else []
    )
    connections = cards.connections()
    providers = {c.id: c.provider for c in connections}
    hosts = connection_index(connections)
    listed: dict[tuple[int, str], set[str]] = {}
    claimed: dict[tuple[int, str], set[str]] = {}
    for project in snapshot:
        for repo in project.repositories:
            # A claim counts whatever the registry says of its state; a link needs "ok".
            as_ok = repo.model_copy(update={"status": "ok"})
            if not isinstance(match := match_repository(as_ok, hosts), str):
                claimed.setdefault(match, set()).add(project.id)
                if repo.status == "ok":
                    listed.setdefault(match, set()).add(project.id)
    table: dict[str, list[tuple[str, str | None]]] = {}
    for row in cards.repositories():
        path = row.project.casefold()
        project_id = row.aifactory_project_id
        key = (row.connection_id, path)
        if bound and not (listed.get(key) == claimed.get(key) == {project_id}):
            project_id = None
        table.setdefault(path, []).append((providers.get(row.connection_id, ""), project_id))
    return table


def project_of(reports: Reports, table: RepoTable) -> str | None:
    """The one project every writer's repositories belong to, else None."""
    found: set[str | None] = set()
    for repos in reports.values():
        if not repos:
            return None
        for report in repos:
            head, sep, tail = report.partition(":")
            provider, path = (head.casefold(), tail) if sep else (None, report)
            matches = [p for kind, p in table.get(path.casefold(), []) if provider in (None, kind)]
            if not matches:
                return None
            found.update(matches)
    return found.pop() if len(found) == 1 else None


def with_report(reports: Reports, writer: str, repo: str | None) -> Reports:
    """``reports`` plus what ``writer`` says now, not yet recorded. Upstream content
    fetched live is judged by it as well as by the row."""
    return {**reports, writer: [*reports.get(writer, []), repo]} if repo else reports


def restrict(  # noqa: PLR0913 — the caller's access and the stores it is judged from
    store: WorkItemStore,
    access: CardAccess,
    tenant: str,
    cards: CardStore,
    settings: Settings,
    tables: dict[str, RepoTable] | None = None,
) -> WorkItemStore:
    """``store`` as ``access`` may read it. Unrestricted callers get it untouched,
    with no repository or registry read."""
    if not access.restricted:
        return store
    tables = {} if tables is None else tables
    if tenant not in tables:
        tables[tenant] = repo_table(cards.scoped(tenant), settings)
    table = tables[tenant]
    return store.scoped(tenant).restricted(
        lambda reports: access.project_visible(project_of(reports, table))
    )


def visible_access_dep(  # noqa: PLR0913 — FastAPI dependency and header declarations
    keystore: Annotated[KeyStore, Depends(keystore_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    x_forwarded_id_token: str | None = Header(default=None, alias="X-Forwarded-Id-Token"),
    x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id"),
) -> CardAccess:
    """``card_access_dep`` where grants apply to the tenant, else no new refusal."""
    settings = get_settings()
    if not grants_on(settings, keystore, resolve_tenant(x_tenant_id, settings)):
        return TENANT_ACCESS
    return card_access_dep(
        keystore=keystore,
        transport=transport,
        authorization=authorization,
        x_api_key=x_api_key,
        x_forwarded_id_token=x_forwarded_id_token,
        x_tenant_id=x_tenant_id,
    )


def visible_store_dep(
    store: Annotated[WorkItemStore, Depends(store_dep)],
    access: Annotated[CardAccess, Depends(visible_access_dep)],
    cards: Annotated[CardStore, Depends(cards_store_dep)],
    x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id"),
) -> WorkItemStore:
    settings = get_settings()
    return restrict(store, access, resolve_tenant(x_tenant_id, settings), cards, settings)


# ── sockets ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Viewer:
    """A socket whose pushes are filtered by its person's grants."""

    identity: Identity
    store: WorkItemStore
    cards: CardStore
    settings: Settings
    transport: httpx.BaseTransport | None

    @property
    def key(self) -> tuple[str, str | None]:
        return self.identity.tenant, self.identity.email

    def seconds_left(self) -> float:
        return self.identity.expires - time.time()

    @property
    def expired(self) -> bool:
        return self.seconds_left() <= 0

    async def filter_batch(
        self, viewers: list[Viewer], message: dict[str, Any], progress: LiveProgress | None
    ) -> list[tuple[dict[str, Any], float] | None]:
        """:func:`filter_for`, reached from the hub without it importing this module."""
        return await filter_for(viewers, message, progress)


def _origin_allowed(origin: str | None, host: str | None, settings: Settings) -> bool:
    """A browser sends ``Origin`` on every upgrade; it must be this host or a CORS one."""
    if not origin:
        return False
    if origin in cors_origins(settings):
        return True
    try:
        parts = urlsplit(origin)
        # Hostnames only: nginx forwards ``Host`` without the port.
        return (
            parts.scheme in ("http", "https")
            and parts.hostname is not None
            and parts.hostname == urlsplit(f"//{host or ''}").hostname
        )
    except ValueError:
        return False


async def authorize_socket(
    websocket: WebSocket,
    *,
    store: WorkItemStore,
    cards: CardStore,
    keystore: KeyStore,
    transport: httpx.BaseTransport | None,
) -> tuple[bool, Viewer | None]:
    """``(rejected, viewer)``; run only after the READ-key check. No viewer means
    the socket is served as before: grants are off, or the caller is a key only."""
    settings = get_settings()
    headers = websocket.headers
    x_tenant_id = headers.get("x-tenant-id")
    if not grants_on(settings, keystore, resolve_tenant(x_tenant_id, settings)):
        return False, None
    authorization, x_api_key = headers.get("authorization"), headers.get("x-api-key")
    try:
        identity = await run_in_threadpool(
            partial(
                identify,
                keystore,
                settings,
                authorization,
                x_api_key,
                headers.get("x-forwarded-id-token"),
                x_tenant_id,
            )
        )
    except HTTPException:
        await websocket.close(code=1008)
        return True, None
    if identity is None:
        return False, None
    scopes = keystore.scopes_for(extract_key(authorization, x_api_key)) or set()
    if COCKPIT in scopes and not _origin_allowed(
        headers.get("origin"), headers.get("host"), settings
    ):
        await websocket.close(code=1008)
        return True, None
    return False, Viewer(identity, store, cards, settings, transport)


def _access(viewer: Viewer) -> CardAccess | None:
    """The viewer's access now; None (send nothing) when it cannot be established."""
    if time.monotonic() < _unavailable.get(viewer.key, 0.0):
        return None
    try:
        access = access_for(viewer.settings, viewer.identity, viewer.transport)
        _unavailable.pop(viewer.key, None)
        return access
    except GrantsUnavailable:
        _unavailable[viewer.key] = time.monotonic() + _GRANTS_RETRY_SECONDS
    except Exception as exc:  # noqa: BLE001 — fail closed, one identity at a time
        logger.warning("live push: access lookup failed (%s)", type(exc).__name__)
    return None


def _render(
    store: WorkItemStore,
    access: CardAccess,
    message: dict[str, Any],
    progress: LiveProgress | None,
) -> dict[str, Any] | None:
    """``message`` rebuilt from what ``store`` returns now: content built before an
    ``await`` is never forwarded, so content and permission are one row version."""
    kind = message.get("type")
    if kind == "snapshot":
        return {"type": "snapshot", "items": [wi.model_dump(mode="json") for wi in store.list()]}
    if kind == "workitem":
        wi = store.get(message["item"]["correlation_key"])
        return None if wi is None else {"type": "workitem", "item": wi.model_dump(mode="json")}
    if kind == "progress" and (
        not access.restricted or (progress is not None and progress.visible_in(store))
    ):
        return message
    return None


def _render_all(
    people: Mapping[tuple[str, str | None], tuple[Viewer, CardAccess | None]],
    message: dict[str, Any],
    progress: LiveProgress | None,
) -> dict[tuple[str, str | None], dict[str, Any] | None]:
    tables: dict[str, RepoTable] = {}
    out: dict[tuple[str, str | None], dict[str, Any] | None] = {}
    for key, (viewer, access) in people.items():
        if access is None:
            continue
        try:
            store = restrict(
                viewer.store,
                access,
                viewer.identity.tenant,
                viewer.cards,
                viewer.settings,
                tables,
            )
            out[key] = _render(store, access, message, progress)
        except Exception as exc:  # noqa: BLE001 — one identity's failure sends it nothing
            logger.warning("live push: filtering failed (%s)", type(exc).__name__)
    return out


async def filter_for(
    viewers: list[Viewer], message: dict[str, Any], progress: LiveProgress | None = None
) -> list[tuple[dict[str, Any], float] | None]:
    """What each of ``viewers`` gets for ``message``, with the ``monotonic()`` after
    which it may no longer be sent; None is nothing."""
    people = {v.key: v for v in viewers if not v.expired}
    accesses = await asyncio.gather(*(run_in_threadpool(_access, v) for v in people.values()))
    rendered = await run_in_threadpool(
        _render_all,
        {key: (v, a) for (key, v), a in zip(people.items(), accesses, strict=True)},
        message,
        progress,
    )
    limits = {key: a.expires for key, a in zip(people, accesses, strict=True) if a is not None}
    payloads = [None if v.expired else rendered.get(v.key) for v in viewers]
    return [
        None if p is None else (p, limits[v.key]) for v, p in zip(viewers, payloads, strict=True)
    ]


class ConsoleGate:
    """May ``viewer`` watch ``spec_id``'s console on ``correlation_key`` right now?

    The item side is kept at most a few seconds; grants are asked every time and
    cached by :mod:`cfactory.grants` alone.
    """

    def __init__(self, viewer: Viewer, correlation_key: str) -> None:
        self._viewer = viewer
        self._key = correlation_key
        self._item: tuple[Reports, RepoTable] = ({}, {})
        self._fresh_until = 0.0

    def _load(self) -> tuple[Reports, RepoTable]:
        viewer, tenant = self._viewer, self._viewer.identity.tenant
        reports = viewer.store.scoped(tenant).reports([self._key]).get(self._key)
        if reports is None:
            return {}, {}
        return reports, repo_table(viewer.cards.scoped(tenant), viewer.settings)

    def allowed(self, spec_id: str, repo: str | None = None) -> float | None:
        """The ``monotonic()`` before which a frame may be sent, or None.
        ``repo`` is what the upstream reports for the task now."""
        viewer = self._viewer
        try:
            # A decision that outlived a limit while being made is made once more.
            for _ in range(2):
                access = access_for(viewer.settings, viewer.identity, viewer.transport)
                if access.restricted and time.monotonic() >= self._fresh_until:
                    started = time.monotonic()
                    self._item = self._load()
                    self._fresh_until = started + _ITEM_TTL_SECONDS
                limit, verdict = access.expires, True
                if access.restricted:
                    limit = min(limit, self._fresh_until)
                    reports, table = self._item
                    writer = writer_id("aifactory", spec_id)
                    verdict = writer in reports and access.project_visible(
                        project_of(with_report(reports, writer, repo), table)
                    )
                if time.monotonic() < limit:
                    return limit if verdict else None
        except Exception as exc:  # noqa: BLE001 — any doubt closes the console
            logger.warning("live agent: access check failed (%s)", type(exc).__name__)
        return None
