"""Read and briefly cache AIFactory's project registry for each bound tenant."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from http import HTTPStatus
from threading import Lock
from time import monotonic
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, SecretStr
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from .config import Settings

logger = logging.getLogger(__name__)
_TTL = 60.0


class RegistryRepository(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    id: str
    provider: str
    instance: str
    namespace: str
    default_branch: str | None
    role: str
    primary: bool
    status: Literal["ok", "conflict", "unresolved"]


class RegistryProject(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    id: str
    slug: str | None
    name: str
    team_id: str | None
    archived: bool
    repositories: tuple[RegistryRepository, ...]


class _RegistryResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    org_id: str
    projects: tuple[RegistryProject, ...]


RegistryRefresh = Callable[[tuple[RegistryProject, ...], str], None]


def fetch_registry(
    settings: Settings, tenant: str, *, transport: httpx.BaseTransport | None = None
) -> tuple[RegistryProject, ...] | None:
    """Return a validated snapshot, or None when no snapshot can be fetched."""
    binding = settings.registry_binding(tenant)
    if binding is None:
        return None
    org_id, key = binding
    try:
        with httpx.Client(
            base_url=settings.aifactory_grants_url,
            headers={"Authorization": f"Bearer {key.get_secret_value()}"},
            timeout=5.0,
            transport=transport,
        ) as client:
            response = client.get(
                f"/api/orgs/{org_id}/registry",
                params={"include_archived": "true"},
                follow_redirects=False,
            )
        snapshot = (
            _RegistryResponse.model_validate_json(response.content)
            if response.status_code == HTTPStatus.OK
            else None
        )
    except Exception:  # noqa: BLE001 — transport and validation errors may carry the key
        snapshot = None
    if snapshot is not None and snapshot.org_id == org_id:
        return snapshot.projects
    logger.warning("AIFactory registry lookup failed")
    return None


@dataclass
class _Snapshot:
    binding: tuple[str, str, SecretStr]
    lock: Lock = field(default_factory=Lock)
    projects: tuple[RegistryProject, ...] = ()
    refresh_after: float = 0.0
    stale: bool = True


# shortcut: snapshots are process-local, use a shared table if replicas disagree visibly
_snapshots: dict[str, _Snapshot] = {}
_snapshots_lock = Lock()


def registry_projects(
    settings: Settings,
    tenant: str,
    *,
    reconcile: RegistryRefresh | None = None,
    transport: httpx.BaseTransport | None = None,
    fresh_only: bool = False,
) -> list[RegistryProject]:
    """The tenant's registry snapshot, refreshed past its TTL. On failure the last
    good one is returned, or ``[]`` with ``fresh_only`` (#636)."""
    binding = settings.registry_binding(tenant)
    if binding is None:
        return []
    cache_binding = (settings.aifactory_grants_url, *binding)
    with _snapshots_lock:
        snapshot = _snapshots.get(tenant)
        if snapshot is None or snapshot.binding != cache_binding:
            snapshot = _snapshots[tenant] = _Snapshot(cache_binding)
    with snapshot.lock:
        if monotonic() >= snapshot.refresh_after:
            projects = fetch_registry(settings, tenant, transport=transport)
            if projects is not None and reconcile is not None:
                try:
                    reconcile(projects, tenant)
                except SQLAlchemyError:
                    logger.warning("AIFactory registry reconciliation failed")
                    projects = None
            snapshot.stale = projects is None
            if projects is not None:
                snapshot.projects = projects
            snapshot.refresh_after = monotonic() + _TTL
        # Decided under the lock, so an old list is never paired with a newer refresh.
        if fresh_only and snapshot.stale:
            return []
        return list(snapshot.projects)


async def refresh_registry_forever(settings: Settings, reconcile: RegistryRefresh) -> None:
    while True:
        await asyncio.gather(
            *(
                run_in_threadpool(registry_projects, settings, tenant, reconcile=reconcile)
                for tenant in settings.registry_tenants
            )
        )
        await asyncio.sleep(_TTL)
