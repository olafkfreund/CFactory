"""Fetch and briefly cache the authorization snapshot for a tenant and caller."""

from __future__ import annotations

import logging
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from http import HTTPStatus
from math import inf
from threading import Lock
from time import monotonic
from types import MappingProxyType
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, SecretStr

from .adapters.base import BaseHTTPAdapter
from .config import Settings
from .models import Service

logger = logging.getLogger(__name__)

Role = Literal["viewer", "member", "admin"]
_TTL = 60.0
_MAX_ENTRIES = 1024


class GrantsUnavailable(RuntimeError):  # noqa: N818 — authorization dependency contract
    """The caller's project grants could not be established."""


class _ProjectGrant(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    id: str
    role: Role


class _GrantResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    org_id: str
    org_admin: bool
    projects: list[_ProjectGrant]


@dataclass(frozen=True)
class Grants:
    org_admin: bool
    roles: Mapping[str, Role]
    # ``monotonic()`` after which this read may no longer authorise anything (#665).
    expires: float = inf


class _GrantsAdapter(BaseHTTPAdapter):
    service = Service.AIFACTORY

    def fetch(self, org_id: str, email: str) -> Grants:
        response = self._client.post(
            f"/api/orgs/{org_id}/grants", json={"email": email}, follow_redirects=False
        )
        if response.status_code != HTTPStatus.OK:
            raise GrantsUnavailable
        data = _GrantResponse.model_validate(response.json())
        roles = {project.id: project.role for project in data.projects}
        if data.org_id != org_id or "" in roles or len(roles) != len(data.projects):
            raise GrantsUnavailable
        return Grants(data.org_admin, MappingProxyType(roles))


@dataclass(frozen=True)
class _CacheEntry:
    binding: tuple[str, str, SecretStr]
    grants: Grants


_cache: OrderedDict[tuple[str, str], _CacheEntry] = OrderedDict()
_cache_lock = Lock()


def fetch_grants(
    settings: Settings,
    tenant: str,
    email: str,
    *,
    transport: httpx.BaseTransport | None = None,
) -> Grants:
    """Read grants from AIFactory. Only successful responses enter the cache."""
    binding = settings.grants_binding(tenant)
    if binding is None:
        raise GrantsUnavailable("Authorization service unavailable")
    org_id, key = binding
    url = settings.aifactory_grants_url
    cache_binding = (url, org_id, key)
    cache_key = (tenant, email)
    with _cache_lock:
        entry = _cache.get(cache_key)
        if (
            entry is not None
            and entry.binding == cache_binding
            and monotonic() < entry.grants.expires
        ):
            _cache.move_to_end(cache_key)
            return entry.grants
        _cache.pop(cache_key, None)

    # The limit counts from before the request: the answer is no newer than that.
    started = monotonic()
    try:
        adapter = _GrantsAdapter(
            url, token=key.get_secret_value(), timeout=5.0, transport=transport
        )
        try:
            grants = replace(adapter.fetch(org_id, email), expires=started + _TTL)
        finally:
            adapter.close()
    except Exception:  # noqa: BLE001 — transport and response details can contain the credential
        logger.warning("AIFactory grants lookup failed")
    else:
        with _cache_lock:
            _cache[cache_key] = _CacheEntry(cache_binding, grants)
            _cache.move_to_end(cache_key)
            if len(_cache) > _MAX_ENTRIES:
                _cache.popitem(last=False)
        return grants
    raise GrantsUnavailable("Authorization service unavailable")
