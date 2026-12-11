"""Match registry repositories to a tenant's configured code connections."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING

from sqlalchemy import select

from .git_config import CODE_PROVIDERS, project_is_addressable, registry_connection_identity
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


def match_repository(repo: RegistryRepository, hosts: ConnectionIndex) -> tuple[int, str] | str:
    if repo.status != "ok":
        return repo.status
    candidates = hosts.get((repo.provider, repo.instance.lower()), ())
    # shortcut: mounted connections cannot safely build clone and API URLs until #626
    if any(mount and repo.namespace.startswith(f"{mount}/") for _, mount in candidates):
        return "unsupported_mount_prefix"
    roots = [connection_id for connection_id, mount in candidates if not mount]
    if len(roots) > 1:
        return "ambiguous"
    if not roots:
        return "connect_required"
    path = repo.namespace
    if (
        len(path) > _REPOSITORY_PATH_MAX
        or path != path.strip()
        or not project_is_addressable(path, repo.provider)
    ):
        return "invalid_repository_path"
    return roots[0], path.casefold()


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
    for project in projects:
        if not project.archived and 0 < len(project.id) <= _PROJECT_ID_MAX:
            _link_project(session, tenant, project, hosts, repositories)


def _link_project(
    session: Session,
    tenant: str,
    project: RegistryProject,
    hosts: ConnectionIndex,
    repositories: RepositoryIndex,
) -> None:
    for repo in project.repositories:
        match = match_repository(repo, hosts)
        if isinstance(match, str):
            continue
        row = repositories.get(match)
        if match not in repositories:
            row = repositories[match] = GitRepositoryRow(
                tenant_id=tenant,
                connection_id=match[0],
                project=repo.namespace,
                aifactory_project_id=project.id,
                import_enabled=False,
                source="registry",
            )
            session.add(row)
        elif row is not None and row.aifactory_project_id is None:
            row.aifactory_project_id = project.id
