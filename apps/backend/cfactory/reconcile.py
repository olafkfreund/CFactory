"""Match registry repositories to a tenant's configured code connections."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING

from sqlalchemy import select

from .git_config import (
    CODE_PROVIDERS,
    GITLAB,
    project_is_addressable,
    registry_connection_identity,
)
from .git_connections import GitRepositoryRow

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from .git_connections import GitConnectionRow
    from .registry import RegistryProject, RegistryRepository

ConnectionIndex = Mapping[tuple[str, str], Sequence[tuple[int, str]]]
RepositoryIndex = dict[tuple[int, str], GitRepositoryRow | None]
_REPOSITORY_PATH_MAX = 256
_PROJECT_ID_MAX = 128


def connection_index(connections: Sequence[GitConnectionRow]) -> ConnectionIndex:
    hosts: dict[tuple[str, str], list[tuple[int, str]]] = defaultdict(list)
    for connection in connections:
        if connection.provider in CODE_PROVIDERS:
            identity = registry_connection_identity(connection.provider, connection.base_url)
            if identity is not None:
                authority, mount = identity
                hosts[connection.provider, authority].append((connection.id, mount))
    return hosts


def _select_gitlab_connection(
    namespace: str, candidates: Sequence[tuple[int, str]]
) -> tuple[int, str] | str:
    matching = [
        (cid, m)
        for cid, m in candidates
        if not m or namespace[: len(m) + 1].casefold() == f"{m}/".casefold()
    ]
    if not matching:
        return "connect_required"
    longest = max(len(m) for _, m in matching)
    best = [(cid, m) for cid, m in matching if len(m) == longest]
    if len(best) > 1:
        return "ambiguous"
    cid, mount = best[0]
    return cid, (namespace[len(mount) + 1 :] if mount else namespace)


def _select_connection(
    repo: RegistryRepository, candidates: Sequence[tuple[int, str]]
) -> tuple[int, str] | str:
    if repo.provider == GITLAB:
        return _select_gitlab_connection(repo.namespace, candidates)
    # shortcut: non-GitLab mounted connections cannot safely build clone and API URLs
    if any(mount and repo.namespace.startswith(f"{mount}/") for _, mount in candidates):
        return "unsupported_mount_prefix"
    roots = [connection_id for connection_id, mount in candidates if not mount]
    if len(roots) > 1:
        return "ambiguous"
    if not roots:
        return "connect_required"
    return roots[0], repo.namespace


def _match(repo: RegistryRepository, hosts: ConnectionIndex) -> tuple[int, str] | str:
    if repo.status != "ok":
        return repo.status
    selected = _select_connection(repo, hosts.get((repo.provider, repo.instance.lower()), ()))
    if isinstance(selected, str):
        return selected
    cid, path = selected
    if (
        len(path) > _REPOSITORY_PATH_MAX
        or path != path.strip()
        or not project_is_addressable(path, repo.provider)
    ):
        return "invalid_repository_path"
    return cid, path


def match_repository(repo: RegistryRepository, hosts: ConnectionIndex) -> tuple[int, str] | str:
    m = _match(repo, hosts)
    return m if isinstance(m, str) else (m[0], m[1].casefold())


def repository_index(rows: Iterable[GitRepositoryRow]) -> RepositoryIndex:
    index: RepositoryIndex = {}
    for row in rows:
        key = row.connection_id, row.project.casefold()
        # Case-only duplicates can already exist. Leave their bindings alone.
        index[key] = None if key in index else row
    return index


def reconcile_registry(
    session: Session,
    tenant: str,
    projects: Sequence[RegistryProject],
    connections: Sequence[GitConnectionRow],
) -> None:
    hosts = connection_index(connections)
    repositories = repository_index(
        session.scalars(
            select(GitRepositoryRow).where(GitRepositoryRow.tenant_id == tenant).with_for_update()
        )
    )
    active = [p for p in projects if not p.archived and 0 < len(p.id) <= _PROJECT_ID_MAX]
    listed = {
        p.id: {m for r in p.repositories if not isinstance(m := match_repository(r, hosts), str)}
        for p in active
    }
    # Fail closed: a registry row its active project no longer lists (or lists but cannot
    # match right now) is unlinked; the loop below relinks it where it now belongs.
    for row in repositories.values():
        if (
            row is not None
            and row.source == "registry"
            and row.aifactory_project_id in listed
            and (row.connection_id, row.project.casefold()) not in listed[row.aifactory_project_id]
        ):
            row.aifactory_project_id = None
    for project in active:
        _link_project(session, tenant, project, hosts, repositories)


def _link_project(
    session: Session,
    tenant: str,
    project: RegistryProject,
    hosts: ConnectionIndex,
    repositories: RepositoryIndex,
) -> None:
    for repo in project.repositories:
        match = _match(repo, hosts)
        if isinstance(match, str):
            continue
        cid, path = match
        key = cid, path.casefold()
        row = repositories.get(key)
        if key not in repositories:
            row = repositories[key] = GitRepositoryRow(
                tenant_id=tenant,
                connection_id=cid,
                project=path,
                aifactory_project_id=project.id,
                import_enabled=False,
                source="registry",
            )
            session.add(row)
        elif row is not None and row.aifactory_project_id is None:
            row.aifactory_project_id = project.id
