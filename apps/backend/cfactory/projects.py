"""Project identities derived from a tenant's git repositories."""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime
from math import trunc
from typing import Any, TypedDict

from .access import TENANT_ACCESS, CardAccess
from .cards import CardStore
from .config import Settings
from .git_connections import repository_view
from .reconcile import (
    ConnectionIndex,
    RepositoryIndex,
    connection_index,
    match_repository,
    repository_index,
)
from .registry import RegistryProject, registry_projects


def slugify(name: str, fallback: str = "") -> str:
    normalized = unicodedata.normalize("NFKD", name).lower()
    return re.sub(r"^-+|-+$", "", re.sub(r"[^a-z0-9]+", "-", normalized)) or fallback


def derive_projects(repos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    projects: dict[str, dict[str, Any]] = {}
    for repo in sorted(repos, key=lambda r: (r.get("created_at") or "", r["id"])):
        project_id = repo.get("aifactory_project_id") or f"repo:{repo['id']}"
        path = repo["project"]
        created_at = repo.get("created_at") or ""
        if project_id not in projects:
            projects[project_id] = {
                "id": project_id,
                "name": path.rsplit("/", 1)[-1] if repo.get("aifactory_project_id") else path,
                "created_at": created_at,
                "repository_ids": [],
                "repo_paths": [],
            }
        project = projects[project_id]
        project["repository_ids"].append(repo["id"])
        project["repo_paths"].append(path)
        if created_at and (not project["created_at"] or created_at < project["created_at"]):
            project["created_at"] = created_at

    result = list(projects.values())
    for project in result:
        pairs = sorted(
            zip(project["repository_ids"], project["repo_paths"], strict=True),
            key=lambda pair: pair[0],
        )
        primary_path = pairs[0][1]
        project["name"] = (
            primary_path if project["id"].startswith("repo:") else primary_path.rsplit("/", 1)[-1]
        )
        project["repository_ids"].sort()
        # Server order is canonical: Unicode casefold, with the original path breaking ties.
        project["repo_paths"].sort(key=lambda path: (path.casefold(), path))
    names = {project["id"]: project["name"] for project in result}
    for project in result:
        if not project["id"].startswith("repo:") and any(
            other is not project
            and names[other["id"]].lower() == project["name"].lower()
            and other["repo_paths"][0] != project["repo_paths"][0]
            for other in result
        ):
            project["name"] = project["repo_paths"][0]
    return sorted(result, key=lambda p: (p["created_at"] or "9999", p["id"]))


def _created(project: dict[str, Any]) -> float:
    try:
        value = project["created_at"]
        created = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            created = created.replace(tzinfo=UTC)
        return trunc(created.timestamp() * 1000)
    except (ValueError, AttributeError):
        return 0


def project_slugs(projects: list[dict[str, Any]]) -> dict[str, str]:
    out = {p["id"]: p["slug"] for p in projects if p.get("slug")}
    used = {slug.lower() for slug in out.values()}
    bases = [slugify(p["name"], slugify(p["id"], "project")) for p in projects]
    for project in sorted(
        (p for p in projects if not p.get("slug")), key=lambda p: (_created(p), p["id"])
    ):
        base = slugify(project["name"], slugify(project["id"], "project"))
        with_id = f"{base}-{slugify(project['id'], 'project')[:8]}"
        slug = with_id if base in used or bases.count(base) > 1 else base
        n = 2
        while slug.lower() in used:
            slug = f"{with_id}-{n}"
            n += 1
        used.add(slug.lower())
        out[project["id"]] = slug
    return out


def matching_projects(projects: list[dict[str, Any]], ref: str) -> list[dict[str, Any]]:
    if not ref:
        return []
    lower = ref.lower()
    slugs = project_slugs(projects)
    canonical = [p for p in projects if slugs[p["id"]].lower() == lower]
    if canonical:
        return canonical
    ids = [p for p in projects if p["id"].lower() == lower]
    if ids:
        return ids
    return [
        p
        for p in projects
        if (isinstance(p.get("slug"), str) and p["slug"] and p["slug"].lower() == lower)
        or slugify(p["name"], p["id"]) == lower
        or f"{slugify(p['name'], p['id'])}-{slugify(p['id'], 'project')[:8]}" == lower
        or any(slugify(path, p["id"]) == lower for path in p["repo_paths"])
    ]


def find_project(projects: list[dict[str, Any]], ref: str) -> dict[str, Any] | None:
    matches = matching_projects(projects, ref)
    return matches[0] if len(matches) == 1 else None


class _ProjectRepository(TypedDict):
    repository_id: int
    path: str
    provider: str
    primary: bool


def _registry_project_view(
    project: RegistryProject,
    hosts: ConnectionIndex,
    rows: RepositoryIndex,
) -> dict[str, Any]:
    repositories: list[_ProjectRepository] = []
    issues = []
    for repo in project.repositories:
        match = match_repository(repo, hosts)
        row = None if isinstance(match, str) else rows.get(match)
        if row is not None and row.aifactory_project_id == project.id:
            repositories.append(
                {
                    "repository_id": row.id,
                    "path": row.project,
                    "provider": repo.provider,
                    "primary": repo.primary,
                }
            )
        elif not project.archived:
            if isinstance(match, str):
                reason = match
            elif row is None:
                reason = "ambiguous" if match in rows else "not_linked"
            else:
                reason = "conflict"
            issues.append({"path": repo.namespace, "provider": repo.provider, "reason": reason})
    return {
        "id": project.id,
        "slug": project.slug,
        "name": project.name,
        "created_at": "",
        "archived": project.archived,
        "registry": True,
        "connect_required": any(
            issue["reason"] in {"connect_required", "unsupported_mount_prefix", "ambiguous"}
            for issue in issues
        ),
        "repositories": repositories,
        "repository_issues": issues,
        "repository_ids": sorted({repo["repository_id"] for repo in repositories}),
        "repo_paths": sorted(
            {repo["path"] for repo in repositories}, key=lambda p: (p.casefold(), p)
        ),
    }


def list_projects(
    store: CardStore, access: CardAccess = TENANT_ACCESS, *, settings: Settings | None = None
) -> list[dict[str, Any]]:
    bound = settings is not None and settings.registry_binding(store.tenant) is not None
    snapshot = (
        registry_projects(settings, store.tenant, reconcile=store.apply_registry)
        if bound and settings
        else []
    )
    repositories = store.repositories()
    registry_ids = {project.id for project in snapshot}
    manual = [
        repository_view(row).model_dump(mode="json")
        for row in repositories
        if row.aifactory_project_id not in registry_ids
    ]
    projects = derive_projects(manual)
    if bound:
        for project in projects:
            project["registry"] = False
        hosts = connection_index(store.connections())
        rows = repository_index(repositories)
        projects.extend(_registry_project_view(project, hosts, rows) for project in snapshot)
    slugs = project_slugs(projects)
    project_ids = registry_ids | {
        repo["aifactory_project_id"] for repo in manual if repo["aifactory_project_id"]
    }
    return [
        {**project, "slug": slugs[project["id"]]}
        for project in projects
        if access.project_visible(project["id"] if project["id"] in project_ids else None)
    ]


def resolve_project(
    store: CardStore,
    ref: str,
    access: CardAccess = TENANT_ACCESS,
    *,
    settings: Settings | None = None,
) -> dict[str, Any]:
    matches = matching_projects(list_projects(store, access, settings=settings), ref)
    return (
        {"project": matches[0]}
        if len(matches) == 1
        else {"error": "ambiguous" if matches else "unknown"}
    )
